#!/usr/bin/env python3
"""Profile catalog and real product lifecycle observations in private mount namespaces."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


# The host stops waiting after 90 s for one live action (ProfileScenario._probe) and after
# 60 s for the catalog (Profiles.snapshot). A run that outlived its SSH session would keep
# changing the product filesystem unobserved, so each run ends, unmount included, before that:
#   live     60 s of commands + 5 s to stop the last one + 15 s to unmount = 80 s
#   catalog  35 s of commands + 5 s to stop the last one + 15 s to unmount = 55 s
LIVE_BUDGET = 60
CATALOG_BUDGET = 35
QUICK = 20           # one query or mount
SLOW = 50            # one product tool that snapshots, deletes or flushes subvolumes
RELEASE_BUDGET = 10  # umount: set aside for cleanup, not taken from the budgets above
TERM_GRACE, KILL_GRACE = 3, 2
ERROR_TAIL = 800

MOUNT_PARENT = '/run'
MOUNTINFO = '/proc/self/mountinfo'
ROOT = Path('/')

_deadline = None


def start_budget(seconds):
    """Every later command also ends when this run's allowance does."""
    global _deadline
    _deadline = time.monotonic() + seconds


def kill_group(proc, signum):
    try:
        os.killpg(proc.pid, signum)
    except ProcessLookupError:
        pass


def stop_group(proc):
    """Stop a command and every descendant in its session; return what it had printed."""
    printed = None
    kill_group(proc, signal.SIGTERM)
    try:
        printed = proc.communicate(timeout=TERM_GRACE)
    except subprocess.TimeoutExpired:
        pass
    # The tool itself can exit on SIGTERM before its children do: kill the whole group.
    kill_group(proc, signal.SIGKILL)
    if printed is None:
        try:
            printed = proc.communicate(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired as late:
            # A descendant left the session and still holds the pipe; do not wait for it.
            printed = (late.output or b'', late.stderr or b'')
    return printed


def output_tail(stdout, stderr):
    return (stdout + stderr).decode(errors='replace').strip()[-ERROR_TAIL:]


def relay(stderr):
    """Tool diagnostics stay in the host's command log, on lines of their own."""
    if stderr.strip():
        try:
            sys.stderr.write(stderr.decode(errors='replace').rstrip('\n') + '\n')
            sys.stderr.flush()
        except (OSError, ValueError):
            pass  # A lost SSH session must not turn into a skipped unmount.


def run_command(argv, *, timeout=QUICK, check=True, reserved=False):
    """The only way this probe starts a program: bounded, in a session of its own.

    When its time is up the whole process group is stopped, so no child of a product
    tool keeps a mount busy. A failure names the tool and ends with the tail of what
    it printed. ``reserved`` time is not taken from the budget of the run.
    """
    limit = timeout if reserved or _deadline is None else min(timeout, _deadline - time.monotonic())
    if limit <= 0:
        raise RuntimeError(f'{argv[0]} was not started: the probe has used up its time budget')
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        stdout, stderr = stop_group(proc)
        relay(stderr)
        raise RuntimeError(f'{argv[0]} timed out after {limit:.1f} s: ' + output_tail(stdout, stderr)) from None
    except BaseException:
        stop_group(proc)
        raise
    if proc.returncode:
        kill_group(proc, signal.SIGKILL)
    relay(stderr)
    if check and proc.returncode:
        raise RuntimeError(f'{argv[0]} exited {proc.returncode}: ' + output_tail(stdout, stderr))
    return {'returncode': proc.returncode, 'stdout': stdout.decode(errors='replace'),
            'stderr': stderr.decode(errors='replace')}


def output(argv, timeout=QUICK):
    return run_command(argv, timeout=timeout)['stdout'].strip()


def mounted(directory):
    # Kernel state, not an exit status: a mount can complete just as its command times
    # out, and a successful umount can uncover another mount at the same path.
    return any(line.split()[4] == directory for line in Path(MOUNTINFO).read_text().splitlines())


def release(directory):
    """Unmount our mountpoint and remove the empty directory; return why that was not done.

    The directory is removed only with rmdir, and only once the kernel no longer lists
    a mount there, so nothing here can recurse into the product filesystem. What stays
    mounted is released when this private mount namespace exits.
    """
    try:
        if mounted(directory):
            problem = ''
            try:
                run_command(['umount', directory], timeout=RELEASE_BUDGET, reserved=True)
            except Exception as error:
                problem = ': ' + str(error)
            if mounted(directory):
                return 'top-level volume was left mounted at ' + directory + problem
        os.rmdir(directory)
    except Exception as error:
        return 'mountpoint ' + directory + ' was left in place: ' + str(error)
    return None


def on_top_level(device, write, prefix, work):
    """Return work(top) with the top-level Btrfs volume mounted at a private directory.

    Caller uses sudo unshare --mount --propagation private. Even a killed
    process cannot leave this mount visible in the DUT service namespace.
    """
    directory = tempfile.mkdtemp(prefix=prefix, dir=MOUNT_PARENT)
    try:
        run_command(['mount', '-t', 'btrfs', '-o', ('rw' if write else 'ro') + ',subvolid=5', device, directory])
        value = work(Path(directory))
    except BaseException as error:
        problem = release(directory)
        if problem:
            # The error of the work stays the verdict; failure_reply() adds this to it.
            error.release_failure = problem
        raise
    problem = release(directory)
    if problem:
        raise RuntimeError(problem)
    return value


def boot_entries(boot, filesystem):
    entries = []
    for path in sorted(Path(boot).glob('*.conf')):
        fields = {}
        for line in path.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            key, value = parts
            if key in ('linux', 'initrd', 'options', 'version', 'sort-key'):
                fields.setdefault(key, []).append(value.strip())
        files = []
        for name in ('linux', 'initrd'):
            for value in fields.get(name, []):
                # BLS paths are relative to the bootloader filesystem, not /boot
                # or the currently booted profile. Other roots are sibling subvolumes.
                target = (Path(filesystem) / value.lstrip('/')).resolve()
                present = (target.is_relative_to(Path(filesystem).resolve())
                           and target.is_file() and target.stat().st_size > 0)
                files.append({'kind': name, 'path': value, 'present': present})
        entries.append({'name': path.name, 'sha256': file_digest(path), 'fields': fields, 'files': files})
    return entries


def snapshot():
    start_budget(CATALOG_BUDGET)
    root = json.loads(output(['findmnt', '-J', '-o', 'SOURCE,FSTYPE,FSROOT,UUID', '/']))['filesystems'][0]
    if root['fstype'] != 'btrfs' or not root.get('uuid'):
        raise RuntimeError('Product profiles require an identified Btrfs root filesystem')
    entries = on_top_level('UUID=' + root['uuid'], False, 'fone-profile-audit-',
                           lambda top: boot_entries('/boot/loader/entries', top))
    return {'root': root, 'listing': output(['list-profiles']), 'entries': entries}


def file_digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def subvolume(path):
    fields = {}
    for line in output(['btrfs', 'subvolume', 'show', str(path)]).splitlines():
        key, sep, value = line.partition(':')
        if sep and key.strip() in ('UUID', 'Parent UUID', 'Subvolume ID'):
            fields[key.strip()] = value.strip()
    return fields


def root_identity():
    root = json.loads(output(['findmnt', '-J', '-o', 'FSTYPE,FSROOT,UUID', '/']))['filesystems'][0]
    if root['fstype'] != 'btrfs' or not root.get('uuid') or not root['fsroot'].startswith('/@'):
        raise RuntimeError('Expected a named product profile on Btrfs')
    return {**root, 'kernel': platform.release(),
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'ssh_invocation': output(['systemctl', 'show', 'ssh.service', '-p', 'InvocationID', '--value']),
            'hostname': Path('/etc/hostname').read_text().strip(),
            'running_hostname': output(['hostname'])}


def os_release(path):
    return dict((k, v.strip('"')) for line in (path / 'etc/os-release').read_text().splitlines()
                if '=' in line and not line.startswith('#') for k, v in [line.split('=', 1)])


def inventory(top):
    # Names and UUIDs remain stable across generation/last-used/boot-counter updates.
    rows = {}
    for line in output(['btrfs', 'subvolume', 'list', '-u', str(top)]).splitlines():
        head, sep, path = line.partition(' path ')
        if sep:
            rows[path] = {'uuid': re.search(r'(?:^| )uuid ([^ ]+)', head)[1],
                          'id': re.search(r'^ID ([0-9]+)', head)[1]}
    return rows


def profile_state(path, token):
    folder = path / ('etc/fone-profile-state-' + token)
    return {name: (folder / name).read_text() if (folder / name).is_file() else None
            for name in ('changed.conf', 'removed.conf', 'added.conf')}


def guard(path):
    names = ('etc/os-release', 'etc/profile_origin', 'etc/fstab', 'etc/hostname',
             'etc/machine-id', 'etc/passwd', 'etc/group', 'etc/sudoers',
             'etc/ssh/ssh_host_ed25519_key.pub', 'etc/NetworkManager/NetworkManager.conf')
    return {name: file_digest(path / name) if (path / name).is_file() else None for name in names}


def canonical_entries(top, names):
    rows = []
    for entry in boot_entries(top / 'boot/loader/entries', top):
        options = entry['fields'].get('options', [''])[0]
        profile = re.findall(r'(?:^|,)subvol=/?(@[^,\s]+)',
                            re.search(r'(?:^|\s)rootflags=([^\s]+)', options)[1])
        if profile and profile[0] in names:
            rows.append({'sha256': entry['sha256'], 'fields': entry['fields'], 'files': entry['files']})
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def receive_stock(top, source, build, pack, archive):
    parent = top / '@stock-snapshots' / f'@Minimal_{build}_stock'
    parent_ids = re.findall(r'^\s*(?:Received )?UUID:\s*([a-f0-9-]{36})$',
                            output(['btrfs', 'subvolume', 'show', str(parent)]), re.M)
    if archive.stat().st_size != pack['size'] or file_digest(archive) != pack['sha256']:
        raise RuntimeError('Profile stock pack size or SHA-256 differs from the manifest')
    header = run_command(['bash', '-o', 'pipefail', '-c',
                          'zstd -dc -- "$1" | btrfs receive --dump | awk \'$1 == "snapshot" || $1 == "subvol"\'',
                          'stock-header', str(archive)], timeout=30)['stdout'].splitlines()
    if len(header) != 1:
        raise RuntimeError('Profile stream must contain one incremental snapshot')
    fields = header[0].split()
    if (fields[:2] != ['snapshot', './' + source.name]
            or not any('parent_uuid=' + uuid in fields for uuid in parent_ids)):
        raise RuntimeError('Profile snapshot name or Minimal parent UUID does not match the DUT')
    run_command(['receive-snapshot', '-y', str(archive)], timeout=65)


def receive_media_stock(top, source, build, pack):
    filename = f'TV-Media-Box_{build}_stock_inc_pack.zst'
    url = pack['url']
    if (not re.fullmatch(r'https://dl-linux-images\.flipp\.dev/rootfs/[A-Za-z0-9=_-]+/' + re.escape(filename), url)
            or not re.fullmatch('[a-f0-9]{64}', pack['sha256'])
            or not 0 < pack['size'] <= 512 * 1024**2):
        raise ValueError('Invalid MediaBox stock download')
    with tempfile.TemporaryDirectory(prefix='fone-media-stock-', dir='/run') as directory:
        archive = Path(directory) / filename
        run_command(['curl', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
                     '--connect-timeout', '8', '--max-time', '70', '--max-filesize', str(pack['size']),
                     '-o', str(archive), url], timeout=75)
        receive_stock(top, source, build, pack, archive)
    if output(['btrfs', 'property', 'get', str(source), 'ro']) != 'ro=true':
        raise RuntimeError('Received MediaBox stock is not read-only')


def install_router_profile(request):
    require_private_root()
    start_budget(150)
    build = os_release(ROOT).get('BUILD_ID', '')
    archive = Path(request['archive'])
    name = f'@Router_{build}_stock'
    if (not re.fullmatch(r'[0-9]{1,9}', build)
            or archive.name != f'Router_{build}_stock_inc_pack.zst'
            or not re.fullmatch(r'/var/tmp/fone-nightly-[a-f0-9]{12}', str(archive.parent))):
        raise ValueError('Router stock does not match the running rootfs')

    def install(top):
        if (top / '@Router').is_dir():
            return {'created': False}
        stock = top / '@stock-snapshots' / name
        if not stock.exists():
            receive_stock(top, stock, build, request['pack'], archive)
        if (output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true'
                or os_release(stock).get('BUILD_ID') != build
                or not (stock / 'usr/lib/systemd/systemd').is_file()):
            raise RuntimeError('Router stock is not a read-only bootable root of the running build')
        output(['create-profile', '-y', '@stock-snapshots/' + name, '@Router'], timeout=SLOW)
        return {'created': True, 'build': build}

    return on_top_level('UUID=' + root_identity()['uuid'], False, 'fone-router-stock-', install)


def install_media_clip(target, clip, token):
    import os
    import pwd
    import re
    import shutil

    if not re.fullmatch(r'/var/tmp/fone-nightly-[a-f0-9]{12}/mediabox-' + token + r'\.mp4', clip):
        raise ValueError('Unexpected MediaBox clip path')
    clip = Path(clip)
    if clip.is_symlink() or not clip.is_file() or not 0 < clip.stat().st_size <= 1024**2:
        raise ValueError('Invalid MediaBox smoke clip')
    home = '/var/lib/fone-mediabox-smoke'
    directory = target / home.lstrip('/')
    directory.mkdir(mode=0o700)
    user = pwd.getpwnam('user')  # The shipped kodi.service runs as user.
    os.chown(directory, user.pw_uid, user.pw_gid)
    video = directory / 'smoke.mp4'
    shutil.copyfile(clip, video)
    os.chown(video, user.pw_uid, user.pw_gid)
    dropin = target / 'etc/systemd/system/kodi.service.d/90-fone-smoke.conf'
    dropin.parent.mkdir(exist_ok=True)
    with dropin.open('x') as stream:
        stream.write(f'[Service]\nEnvironment=HOME={home} XDG_CONFIG_HOME={home}/.config '
                     f'XDG_CACHE_HOME={home}/.cache XDG_DATA_HOME={home}/.local/share\n')


KINDS = ('Desktop', 'Minimal', 'Router', 'TV-Media-Box')
PRODUCT_TOOLS = ('create-profile', 'create-snapshot', 'delete-profile', 'delete-snapshot', 'boot-profile')
# Only these write through the top-level mount (the sentinel in the original profile).
# Every other change is made by a product tool on its own mount, or through /.
WRITES_TOP_LEVEL = ('create', 'cleanup')


class Scenario:
    """Names and paths of one test-owned clone under the mounted top-level volume."""

    def __init__(self, request, root, top):
        self.request, self.root, self.top = request, root, top
        self.token, self.kind = request['token'], request['kind']
        self.name = clone_name(request)
        self.original = request.get('original')
        self.origin_name = root['fsroot'].removeprefix('/') if not self.original else self.original['name']
        self.origin = top / self.origin_name
        self.target = top / self.name
        self.installed = top / ('@' + self.kind)
        self.sentinel = self.origin / ('etc/fone-profile-origin-' + self.token)
        self.state = ROOT / ('etc/fone-profile-state-' + self.token)


def clone_name(request):
    token, kind = request['token'], request['kind']
    if not re.fullmatch('[a-f0-9]{32}', token) or kind not in KINDS:
        raise ValueError('Invalid profile scenario identity')
    return '@' + kind + '_FoTest_' + token


def require_private_root():
    if os.geteuid() != 0 or os.readlink('/proc/self/ns/mnt') == os.readlink('/proc/1/ns/mnt'):
        raise RuntimeError('Profile probe requires root in a private mount namespace')


def owned_snapshot(s, path):
    return path.startswith('@snapshots/' + s.name + '_') and path.endswith('_fone-' + s.token)


def require_booted_clone(s):
    if s.root['fsroot'] != '/' + s.name or subvolume(s.target)['UUID'] != s.request['target_uuid']:
        raise RuntimeError('Refusing data changes outside the booted owned profile')


def protected_profiles(s):
    return {path.name: {'config': guard(path), 'test_state': profile_state(path, s.token)}
            for path in sorted({s.origin, s.installed})
            if not s.request.get('media_smoke') or path.is_dir()}


def inspect(s, path):
    return {'name': path.name, 'subvolume': subvolume(path), 'release': os_release(path),
            'hostname': (path / 'etc/hostname').read_text().strip(),
            'state': profile_state(path, s.token),
            'machine_id': (path / 'etc/machine-id').read_text().strip()}


def runtime(s):
    current = root_identity()
    active = s.top / current['fsroot'].removeprefix('/')
    return {**current, 'profile': inspect(s, active),
            'ssh_active': output(['systemctl', 'is-active', 'ssh.service']),
            'default_target': output(['systemctl', 'get-default']),
            'default_target_active': unit_state(['systemctl', 'is-active', 'default.target']),
            'system_running': unit_state(['systemctl', 'is-system-running']),
            'failed_units': output(['systemctl', '--failed', '--no-legend', '--plain', '--no-pager']),
            'origin_sentinel': s.sentinel.read_text() if s.sentinel.exists() else None}


def unit_state(argv):
    # These exit non-zero for an ordinary answer such as "inactive" or "degraded".
    result = run_command(argv, check=False)
    return (result['stdout'] + result['stderr']).strip()


def require_product_tools():
    for tool in PRODUCT_TOOLS:
        if not shutil.which(tool):
            raise RuntimeError('Missing product tool: ' + tool)
    if '--profile' not in output(['create-snapshot', '--help']):
        raise RuntimeError('Installed create-snapshot cannot target a profile')


def golden_base(s):
    """The read-only stock snapshot that the installed profile of this kind was shipped from."""
    if s.request.get('media_smoke'):
        build = os_release(s.origin).get('BUILD_ID', '')
        if not re.fullmatch(r'[0-9]{1,9}', build):
            raise RuntimeError('Booted root does not identify its MediaBox stock build')
        stock_name = f'@TV-Media-Box_{build}_stock'
    else:
        if not s.installed.is_dir():
            raise RuntimeError('Shipped profile is not installed: @' + s.kind)
        stock_name = next(line.split('=', 1)[1] for line in (s.installed / 'etc/profile_origin').read_text().splitlines()
                          if line.startswith('origin_stock_name='))
    if not re.fullmatch('@' + s.kind + r'_[0-9]+_stock', stock_name):
        raise RuntimeError('Installed profile does not identify a shipped golden base')
    stock = s.top / '@stock-snapshots' / stock_name
    if s.request.get('media_smoke') and not stock.exists():
        return stock
    if output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true':
        raise RuntimeError('Shipped golden base is not read-only')
    if not (stock / 'usr/lib/systemd/systemd').is_file():
        raise RuntimeError('Golden base is not a bootable systemd product root')
    return stock


def preflight(s):
    require_product_tools()
    stock = golden_base(s)
    if s.target.exists() or s.sentinel.exists():
        raise RuntimeError('Test-owned paths already exist')
    base = runtime(s)
    catalog = inventory(s.top)
    stock_info = {'stock_subvolume': None}
    if stock.exists():
        stock_info.update(stock_subvolume=subvolume(stock), stock_release=os_release(stock),
                          stock_kernels=sorted(p.name for p in (stock / 'usr/lib/modules').iterdir()
                                               if (p / 'vmlinuz').is_file()),
                          stock_default_target=(stock / 'etc/systemd/system/default.target').readlink().name)
    return {'name': s.origin_name, 'filesystem_uuid': s.root['uuid'],
            'subvolume': subvolume(s.origin), 'guard': protected_profiles(s), 'runtime': base,
            'catalog': catalog, 'entries': canonical_entries(s.top, catalog),
            'source': '@stock-snapshots/' + stock.name,
            'name_new': s.name, **stock_info,
            **({'media_build': os_release(s.origin).get('BUILD_ID')} if s.request.get('media_smoke') else {})}


def create(s, *, preserve_sentinel=False):
    if s.root['fsroot'] != '/' + s.original['name'] or s.target.exists():
        raise RuntimeError('Creation must start from the original root with absent test paths')
    stock = s.top / s.original['source']
    if s.request.get('media_smoke') and s.original['stock_subvolume'] is None and stock.exists():
        raise RuntimeError('A MediaBox stock appeared after preflight')
    expected = 'original-' + s.token + '\n'
    if preserve_sentinel:
        if not s.sentinel.is_file() or s.sentinel.read_text() != expected:
            raise RuntimeError('Original profile sentinel was changed or missing')
    else:
        if s.sentinel.exists():
            raise RuntimeError('Creation must start from the original root with absent test paths')
        s.sentinel.write_text(expected)
    if s.request.get('media_smoke') and s.original['stock_subvolume'] is None:
        receive_media_stock(s.top, stock, s.original['media_build'], s.request['stock_pack'])
    output(['create-profile', '-y', s.original['source'], s.name], timeout=SLOW)
    if s.request.get('media_smoke'):
        install_media_clip(s.target, s.request['media_clip'], s.token)
    return inspect(s, s.target)


def seed(s):
    require_booted_clone(s)
    s.state.mkdir(mode=0o700)
    (s.state / 'changed.conf').write_text('before-' + s.token + '\n')
    (s.state / 'removed.conf').write_text('keep-' + s.token + '\n')
    prior = inventory(s.top)
    output(['create-snapshot', '-y', '--profile', s.name, 'fone-' + s.token], timeout=SLOW)
    added = set(inventory(s.top)) - set(prior)
    if len(added) != 1:
        raise RuntimeError('Snapshot command did not create one restore point')
    point = added.pop()
    if not owned_snapshot(s, point):
        raise RuntimeError('Unexpected restore-point identity')
    return {'runtime': runtime(s), 'snapshot': point, 'snapshot_subvolume': subvolume(s.top / point),
            'snapshot_readonly': output(['btrfs', 'property', 'get', str(s.top / point), 'ro']) == 'ro=true'}


def change(s):
    require_booted_clone(s)
    (s.state / 'changed.conf').write_text('after-' + s.token + '\n')
    (s.state / 'removed.conf').unlink()
    (s.state / 'added.conf').write_text('added-' + s.token + '\n')
    output(['hostnamectl', 'set-hostname', 'fone-' + s.kind.lower() + '-' + s.token[:8]])
    output(['sync'], timeout=SLOW)
    return runtime(s)


def rollback(s):
    if s.root['fsroot'] != '/' + s.original['name']:
        raise RuntimeError('Rollback must run from the original root, with clone unmounted')
    point = s.request['snapshot']
    if not owned_snapshot(s, point):
        raise RuntimeError('Refusing a restore point outside this scenario')
    if subvolume(s.top / point) != s.request['snapshot_subvolume']:
        raise RuntimeError('Restore-point identity changed')
    if subvolume(s.target)['UUID'] != s.request['target_uuid']:
        raise RuntimeError('Profile being rolled back was replaced unexpectedly')
    output(['create-profile', '-y', '--no-keep', point, s.name], timeout=SLOW)
    return inspect(s, s.target)


def cleanup(s, *, preserve_sentinel=False):
    if s.root['fsroot'] != '/' + s.original['name'] or subvolume(s.origin) != s.original['subvolume']:
        raise RuntimeError('Cleanup requires the exact original mounted profile')
    # A reboot can leave no source test directory. Never recursively delete roots.
    if s.target.exists():
        output(['delete-profile', '-y', s.name], timeout=SLOW)
    for path in inventory(s.top):
        if owned_snapshot(s, path):
            output(['delete-snapshot', '-y', path], timeout=SLOW)
        elif path.startswith(s.name + '_old_'):
            output(['delete-profile', '-y', path], timeout=SLOW)
    if s.sentinel.exists():
        if s.sentinel.read_text() != 'original-' + s.token + '\n':
            raise RuntimeError('Original profile sentinel was changed')
        if not preserve_sentinel:
            if (s.request.get('media_smoke') and s.original['source'] not in s.original['catalog']
                    and (s.top / s.original['source']).exists()):
                output(['delete-snapshot', '-y', s.original['source']], timeout=SLOW)
            s.sentinel.unlink()
    return {'runtime': runtime(s), 'guard': protected_profiles(s), 'catalog': inventory(s.top),
            'entries': canonical_entries(s.top, list(s.original.get('catalog', {})))}


# Each of these needs the receipt that preflight returned.
ACTIONS = {'create': create, 'seed': seed, 'change': change, 'runtime': runtime,
           'rollback': rollback, 'cleanup': cleanup}


def perform(action, s):
    if s.original and subvolume(s.origin) != s.original['subvolume']:
        raise RuntimeError('Original profile subvolume identity changed')
    if action == 'preflight':
        return preflight(s)
    if not s.original:
        raise ValueError('Missing original profile receipt')
    if action not in ACTIONS:
        raise ValueError('Unknown real profile action: ' + action)
    return ACTIONS[action](s)


def live(action, request):
    """Operate only a named test-owned clone of an installed Flipper stock.

    The original profile is only given a uniquely named sentinel; its configuration,
    boot order and existing data are never rewritten. The host owns recovery.
    """
    media_receive = action == 'create' and request.get('media_smoke') and 'stock_pack' in request
    start_budget(180 if media_receive else LIVE_BUDGET)
    clone_name(request)
    if request.get('media_smoke') and request['kind'] != 'TV-Media-Box':
        raise ValueError('MediaBox smoke requires TV-Media-Box')
    require_private_root()
    root = root_identity()
    original = request.get('original')
    if original and root['uuid'] != original['filesystem_uuid']:
        raise RuntimeError('DUT filesystem identity changed')
    return on_top_level('UUID=' + root['uuid'], action in WRITES_TOP_LEVEL, 'fone-live-profiles-',
                        lambda top: perform(action, Scenario(request, root, top)))


def failure_reply(error):
    """The action's own error first, then anything its cleanup could not release."""
    text = type(error).__name__ + ': ' + str(error)
    problem = getattr(error, 'release_failure', None)
    return {'status': 'failed', 'error': text + ('; cleanup: ' + problem if problem else '')}


def main(argv, stdin):
    try:
        if len(argv) == 1:
            value = snapshot()
        elif argv[1:] == ['install-router']:
            value = install_router_profile(json.load(stdin))
        elif len(argv) == 3 and argv[1] == 'live':
            value = live(argv[2], json.load(stdin))
        else:
            raise ValueError('Unexpected profile probe arguments')
        return 0, json.dumps(value if len(argv) == 1 else {'status': 'passed', 'value': value})
    except Exception as error:
        return 1, json.dumps(failure_reply(error))


if __name__ == '__main__':
    code, reply = main(sys.argv, sys.stdin)
    print(reply)
    raise SystemExit(code)
