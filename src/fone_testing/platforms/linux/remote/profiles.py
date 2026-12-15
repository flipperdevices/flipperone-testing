#!/usr/bin/env python3
"""Profile catalog and real product lifecycle observations in private mount namespaces."""
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import time


class Profile(Enum):
    """Shipped names by role, newest to oldest. Shared by the host and DUT."""
    DESKTOP = ('Desktop-Computer', 'Desktop')
    BASE = ('Basic', 'Minimal')
    ROUTER = ('Router',)
    MEDIA_BOX = ('TV-Media-Box',)

    @property
    def canonical(self):
        return self.value[0]

    @classmethod
    def from_name(cls, name):
        for role in cls:
            if role.matches(name):
                return role
        raise ValueError(f'Unknown shipped profile: {name}')

    def matches(self, name):
        return name in self.value

    def resolve(self, names):
        found = [name for name in names if self.matches(name)]
        if len(found) != 1:
            raise ValueError(f'Expected exactly one {self.name} profile, found {found}')
        return found[0]

    def __str__(self):
        return self.canonical


def profile_packs(files, build, *, prefix="", roles=Profile):
    """Resolve each role from the packs present in this build's manifest."""
    packs = [path.removeprefix(prefix) for path in files if path.startswith(prefix)]
    full = [path for path in packs if path.endswith('_stock_pack.zst')]
    suffix = f'_{build}_stock_pack.zst'
    if len(full) != 1 or not full[0].endswith(suffix):
        raise ValueError(f'Expected one full profile pack for build {build}')
    base = full[0].removesuffix(suffix)
    suffix = f'_{build}_stock_inc_pack.zst'
    increments = [path.removesuffix(suffix) for path in packs if path.endswith(suffix)]
    return {role: role.resolve([base] if role is Profile.BASE else increments) for role in roles}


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










def receive_stock(top, source, build, pack, archive):
    stocks = top / '@stock-snapshots'
    base = Profile.BASE.resolve(name for name in Profile.BASE.value if (stocks / f'@{name}_{build}_stock').exists())
    parent = stocks / f'@{base}_{build}_stock'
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
        raise RuntimeError('Profile snapshot name or base parent UUID does not match the DUT')
    run_command(['receive-snapshot', '-y', str(archive)], timeout=65)




def install_router_profile(request):
    require_private_root()
    start_budget(150)
    build = os_release(ROOT).get('BUILD_ID', '')
    archive = Path(request['archive'])
    router = Profile.ROUTER.canonical
    name = f'@{router}_{build}_stock'
    if (not re.fullmatch(r'[0-9]{1,9}', build)
            or archive.name != f'{router}_{build}_stock_inc_pack.zst'
            or not re.fullmatch(r'/var/tmp/fone-nightly-[a-f0-9]{12}', str(archive.parent))):
        raise ValueError('Router stock does not match the running rootfs')

    def install(top):
        if (top / ('@' + router)).is_dir():
            return {'created': False}
        stock = top / '@stock-snapshots' / name
        if not stock.exists():
            receive_stock(top, stock, build, request['pack'], archive)
        if (output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true'
                or os_release(stock).get('BUILD_ID') != build
                or not (stock / 'usr/lib/systemd/systemd').is_file()):
            raise RuntimeError('Router stock is not a read-only bootable root of the running build')
        output(['create-profile', '-y', '@stock-snapshots/' + name, '@' + router], timeout=SLOW)
        return {'created': True, 'build': build}

    return on_top_level('UUID=' + root_identity()['uuid'], False, 'fone-router-stock-', install)



def require_private_root():
    if os.geteuid() != 0 or os.readlink('/proc/self/ns/mnt') == os.readlink('/proc/1/ns/mnt'):
        raise RuntimeError('Profile probe requires root in a private mount namespace')



def subvolume(path):
    fields = {}
    for line in output(['btrfs', 'subvolume', 'show', str(path)]).splitlines():
        key, sep, value = line.partition(':')
        if sep and key.strip() in ('UUID', 'Parent UUID', 'Subvolume ID'):
            fields[key.strip()] = value.strip()
    return fields



def profile_build(root):
    """Read os-release with symlinks resolved inside this profile, as after boot."""
    pending, resolved, links = ['etc', 'os-release'], [], 0
    while pending:
        part = pending.pop(0)
        if part in ('', '.', '/'):
            continue
        if part == '..':
            resolved = resolved[:-1]
            continue
        path = root.joinpath(*resolved, part)
        if path.is_symlink():
            links += 1
            if links > 40:
                raise RuntimeError('Profile os-release symlink loop')
            target = Path(os.readlink(path))
            if target.is_absolute():
                resolved = []
            pending = list(target.parts) + pending
        else:
            resolved.append(part)
    builds = []
    for line in root.joinpath(*resolved).read_text().splitlines():
        key, separator, value = line.partition('=')
        if separator and key == 'BUILD_ID':
            builds.extend(shlex.split(value))
    if len(builds) != 1:
        raise RuntimeError('Profile os-release has no unambiguous BUILD_ID')
    return builds[0]


def main(argv, stdin):
    try:
        if len(argv) == 1:
            value = snapshot()
        elif argv[1:] == ['install-router']:
            value = install_router_profile(json.load(stdin))
        else:
            raise ValueError('Unexpected profile IO arguments')
        return 0, json.dumps(value if len(argv) == 1 else {'status': 'passed', 'value': value})
    except Exception as error:
        return 1, json.dumps({'status': 'failed', 'error': type(error).__name__ + ': ' + str(error)})


if __name__ == '__main__':
    code, reply = main(sys.argv, sys.stdin)
    print(reply)
    raise SystemExit(code)
