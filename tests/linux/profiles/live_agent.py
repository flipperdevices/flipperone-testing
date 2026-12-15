#!/usr/bin/env python3
"""Test-owned profile clones, boot, rollback and restoration observations."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile


if __package__:
    from fone_testing.platforms.linux.remote import profiles as device
else:
    import profiles as device


def inventory(top):
    # Names and UUIDs remain stable across generation/last-used/boot-counter updates.
    rows = {}
    for line in device.output(['btrfs', 'subvolume', 'list', '-u', str(top)]).splitlines():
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
    return {name: device.file_digest(path / name) if (path / name).is_file() else None for name in names}


def canonical_entries(top, names):
    rows = []
    for entry in device.boot_entries(top / 'boot/loader/entries', top):
        options = entry['fields'].get('options', [''])[0]
        profile = re.findall(r'(?:^|,)subvol=/?(@[^,\s]+)',
                            re.search(r'(?:^|\s)rootflags=([^\s]+)', options)[1])
        if profile and profile[0] in names:
            rows.append({'sha256': entry['sha256'], 'fields': entry['fields'], 'files': entry['files']})
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def receive_media_stock(top, source, build, pack):
    filename = f'{device.Profile.MEDIA_BOX}_{build}_stock_inc_pack.zst'
    url = pack['url']
    if (not re.fullmatch(r'https://dl-linux-images\.flipp\.dev/rootfs/[A-Za-z0-9=_-]+/' + re.escape(filename), url)
            or not re.fullmatch('[a-f0-9]{64}', pack['sha256'])
            or not 0 < pack['size'] <= 512 * 1024**2):
        raise ValueError('Invalid MediaBox stock download')
    with tempfile.TemporaryDirectory(prefix='fone-media-stock-', dir='/run') as directory:
        archive = Path(directory) / filename
        device.run_command(['curl', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
                     '--connect-timeout', '8', '--max-time', '70', '--max-filesize', str(pack['size']),
                     '-o', str(archive), url], timeout=75)
        device.receive_stock(top, source, build, pack, archive)
    if device.output(['btrfs', 'property', 'get', str(source), 'ro']) != 'ro=true':
        raise RuntimeError('Received MediaBox stock is not read-only')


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


PRODUCT_TOOLS = ('create-profile', 'create-snapshot', 'delete-profile', 'delete-snapshot', 'boot-profile')
# Only these write through the top-level mount (the sentinel in the original profile).
# Every other change is made by a product tool on its own mount, or through /.
WRITES_TOP_LEVEL = ('create', 'cleanup')


class Scenario:
    """Names and paths of one test-owned clone under the mounted top-level volume."""

    def __init__(self, request, root, top):
        self.original = request.get('original')
        role = device.Profile.from_name(request['kind'])
        if not self.original:
            installed = [name for name in role.value if (top / ('@' + name)).is_dir()]
            # HDMI smoke can fetch an absent MediaBox stock. Pin the name for cleanup.
            if installed or not request.get('media_smoke'):
                request = {**request, 'kind': role.resolve(installed)}
        self.request, self.root, self.top = request, root, top
        self.token, self.kind = request['token'], request['kind']
        self.name = '@' + self.kind + '_FoTest_' + self.token
        self.origin_name = root['fsroot'].removeprefix('/') if not self.original else self.original['name']
        self.origin = top / self.origin_name
        self.target = top / self.name
        self.installed = top / ('@' + self.kind)
        self.sentinel = self.origin / ('etc/fone-profile-origin-' + self.token)
        self.state = device.ROOT / ('etc/fone-profile-state-' + self.token)


def validate_token(request):
    if not re.fullmatch('[a-f0-9]{32}', request['token']):
        raise ValueError('Invalid profile scenario identity')


def owned_snapshot(s, path):
    return path.startswith('@snapshots/' + s.name + '_') and path.endswith('_fone-' + s.token)


def require_booted_clone(s):
    if s.root['fsroot'] != '/' + s.name or device.subvolume(s.target)['UUID'] != s.request['target_uuid']:
        raise RuntimeError('Refusing data changes outside the booted owned profile')


def protected_profiles(s):
    return {path.name: {'config': guard(path), 'test_state': profile_state(path, s.token)}
            for path in sorted({s.origin, s.installed})
            if not s.request.get('media_smoke') or path.is_dir()}


def inspect(s, path):
    return {'name': path.name, 'subvolume': device.subvolume(path), 'release': device.os_release(path),
            'hostname': (path / 'etc/hostname').read_text().strip(),
            'state': profile_state(path, s.token),
            'machine_id': (path / 'etc/machine-id').read_text().strip()}


def runtime(s):
    current = device.root_identity()
    active = s.top / current['fsroot'].removeprefix('/')
    return {**current, 'profile': inspect(s, active),
            'ssh_active': device.output(['systemctl', 'is-active', 'ssh.service']),
            'default_target': device.output(['systemctl', 'get-default']),
            'default_target_active': unit_state(['systemctl', 'is-active', 'default.target']),
            'system_running': unit_state(['systemctl', 'is-system-running']),
            'failed_units': device.output(['systemctl', '--failed', '--no-legend', '--plain', '--no-pager']),
            'origin_sentinel': s.sentinel.read_text() if s.sentinel.exists() else None}


def unit_state(argv):
    # These exit non-zero for an ordinary answer such as "inactive" or "degraded".
    result = device.run_command(argv, check=False)
    return (result['stdout'] + result['stderr']).strip()


def require_product_tools():
    for tool in PRODUCT_TOOLS:
        if not shutil.which(tool):
            raise RuntimeError('Missing product tool: ' + tool)
    if '--profile' not in device.output(['create-snapshot', '--help']):
        raise RuntimeError('Installed create-snapshot cannot target a profile')


def golden_base(s):
    """The read-only stock snapshot that the installed profile of this kind was shipped from."""
    if s.request.get('media_smoke'):
        build = device.os_release(s.origin).get('BUILD_ID', '')
        if not re.fullmatch(r'[0-9]{1,9}', build):
            raise RuntimeError('Booted root does not identify its MediaBox stock build')
        stock_name = f'@{s.kind}_{build}_stock'
    else:
        stock_name = next(line.split('=', 1)[1] for line in (s.installed / 'etc/profile_origin').read_text().splitlines()
                          if line.startswith('origin_stock_name='))
    if not re.fullmatch('@' + re.escape(s.kind) + r'_[0-9]+_stock', stock_name):
        raise RuntimeError('Installed profile does not identify a shipped golden base')
    stock = s.top / '@stock-snapshots' / stock_name
    if s.request.get('media_smoke') and not stock.exists():
        return stock
    if device.output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true':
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
        stock_info.update(stock_subvolume=device.subvolume(stock), stock_release=device.os_release(stock),
                          stock_kernels=sorted(p.name for p in (stock / 'usr/lib/modules').iterdir()
                                               if (p / 'vmlinuz').is_file()),
                          stock_default_target=(stock / 'etc/systemd/system/default.target').readlink().name)
    return {'kind': s.kind, 'name': s.origin_name, 'filesystem_uuid': s.root['uuid'],
            'subvolume': device.subvolume(s.origin), 'guard': protected_profiles(s), 'runtime': base,
            'catalog': catalog, 'entries': canonical_entries(s.top, catalog),
            'source': '@stock-snapshots/' + stock.name,
            'name_new': s.name, **stock_info,
            **({'media_build': device.os_release(s.origin).get('BUILD_ID')} if s.request.get('media_smoke') else {})}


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
    device.output(['create-profile', '-y', s.original['source'], s.name], timeout=device.SLOW)
    if s.request.get('media_smoke'):
        install_media_clip(s.target, s.request['media_clip'], s.token)
    return inspect(s, s.target)


def seed(s):
    require_booted_clone(s)
    s.state.mkdir(mode=0o700)
    (s.state / 'changed.conf').write_text('before-' + s.token + '\n')
    (s.state / 'removed.conf').write_text('keep-' + s.token + '\n')
    prior = inventory(s.top)
    device.output(['create-snapshot', '-y', '--profile', s.name, 'fone-' + s.token], timeout=device.SLOW)
    added = set(inventory(s.top)) - set(prior)
    if len(added) != 1:
        raise RuntimeError('Snapshot command did not create one restore point')
    point = added.pop()
    if not owned_snapshot(s, point):
        raise RuntimeError('Unexpected restore-point identity')
    return {'runtime': runtime(s), 'snapshot': point, 'snapshot_subvolume': device.subvolume(s.top / point),
            'snapshot_readonly': device.output(['btrfs', 'property', 'get', str(s.top / point), 'ro']) == 'ro=true'}


def change(s):
    require_booted_clone(s)
    (s.state / 'changed.conf').write_text('after-' + s.token + '\n')
    (s.state / 'removed.conf').unlink()
    (s.state / 'added.conf').write_text('added-' + s.token + '\n')
    device.output(['hostnamectl', 'set-hostname', 'fone-' + s.kind.lower() + '-' + s.token[:8]])
    device.output(['sync'], timeout=device.SLOW)
    return runtime(s)


def rollback(s):
    if s.root['fsroot'] != '/' + s.original['name']:
        raise RuntimeError('Rollback must run from the original root, with clone unmounted')
    point = s.request['snapshot']
    if not owned_snapshot(s, point):
        raise RuntimeError('Refusing a restore point outside this scenario')
    if device.subvolume(s.top / point) != s.request['snapshot_subvolume']:
        raise RuntimeError('Restore-point identity changed')
    if device.subvolume(s.target)['UUID'] != s.request['target_uuid']:
        raise RuntimeError('Profile being rolled back was replaced unexpectedly')
    device.output(['create-profile', '-y', '--no-keep', point, s.name], timeout=device.SLOW)
    return inspect(s, s.target)


def cleanup(s, *, preserve_sentinel=False):
    if s.root['fsroot'] != '/' + s.original['name'] or device.subvolume(s.origin) != s.original['subvolume']:
        raise RuntimeError('Cleanup requires the exact original mounted profile')
    # A reboot can leave no source test directory. Never recursively delete roots.
    if s.target.exists():
        device.output(['delete-profile', '-y', s.name], timeout=device.SLOW)
    for path in inventory(s.top):
        if owned_snapshot(s, path):
            device.output(['delete-snapshot', '-y', path], timeout=device.SLOW)
        elif path.startswith(s.name + '_old_'):
            device.output(['delete-profile', '-y', path], timeout=device.SLOW)
    if s.sentinel.exists():
        if s.sentinel.read_text() != 'original-' + s.token + '\n':
            raise RuntimeError('Original profile sentinel was changed')
        if not preserve_sentinel:
            if (s.request.get('media_smoke') and s.original['source'] not in s.original['catalog']
                    and (s.top / s.original['source']).exists()):
                device.output(['delete-snapshot', '-y', s.original['source']], timeout=device.SLOW)
            s.sentinel.unlink()
    return {'runtime': runtime(s), 'guard': protected_profiles(s), 'catalog': inventory(s.top),
            'entries': canonical_entries(s.top, list(s.original.get('catalog', {})))}


# Each of these needs the receipt that preflight returned.
ACTIONS = {'create': create, 'seed': seed, 'change': change, 'runtime': runtime,
           'rollback': rollback, 'cleanup': cleanup}


def perform(action, s):
    if s.original and device.subvolume(s.origin) != s.original['subvolume']:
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
    device.start_budget(180 if media_receive else device.LIVE_BUDGET)
    validate_token(request)
    if request.get('media_smoke') and not device.Profile.MEDIA_BOX.matches(request['kind']):
        raise ValueError(f'MediaBox smoke requires {device.Profile.MEDIA_BOX}')
    device.require_private_root()
    root = device.root_identity()
    original = request.get('original')
    if original and root['uuid'] != original['filesystem_uuid']:
        raise RuntimeError('DUT filesystem identity changed')
    return device.on_top_level('UUID=' + root['uuid'], action in WRITES_TOP_LEVEL, 'fone-live-profiles-',
                        lambda top: perform(action, Scenario(request, root, top)))


def failure_reply(error):
    """The action's own error first, then anything its cleanup could not release."""
    text = type(error).__name__ + ': ' + str(error)
    problem = getattr(error, 'release_failure', None)
    return {'status': 'failed', 'error': text + ('; cleanup: ' + problem if problem else '')}


def main(argv, stdin):
    try:
        if len(argv) == 1:
            value = device.snapshot()
        elif argv[1:] == ['install-router']:
            value = device.install_router_profile(json.load(stdin))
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
