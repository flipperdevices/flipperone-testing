#!/usr/bin/env python3
"""Profile catalog and real product lifecycle observations in private mount namespaces."""
import json
from pathlib import Path
import subprocess
import tempfile


def output(argv):
    return subprocess.check_output(argv, timeout=20).decode().strip()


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
    root = json.loads(output(['findmnt', '-J', '-o', 'SOURCE,FSTYPE,FSROOT,UUID', '/']))['filesystems'][0]
    if root['fstype'] != 'btrfs' or not root.get('uuid'):
        raise RuntimeError('Product profiles require an identified Btrfs root filesystem')
    # Caller uses sudo unshare --mount --propagation private. Even a killed
    # process cannot leave this mount visible in the DUT service namespace.
    with tempfile.TemporaryDirectory(prefix='fone-profile-audit-', dir='/run') as directory:
        output(['mount', '-t', 'btrfs', '-o', 'ro,subvolid=5', 'UUID=' + root['uuid'], directory])
        try:
            entries = boot_entries('/boot/loader/entries', directory)
        finally:
            output(['umount', directory])
    return {'root': root, 'listing': output(['list-profiles']), 'entries': entries}


def run_command(argv, *, timeout=30, check=True):
    """A failed/timed-out CLI must not leave descendants holding our namespace."""
    import os
    import signal
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        stdout, _ = proc.communicate(timeout=timeout)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=3)
        except ProcessLookupError:
            pass
        raise
    text = stdout.decode(errors='replace')
    if check and proc.returncode:
        raise RuntimeError(f'{argv[0]} exited {proc.returncode}: {text[-1500:]}')
    return {'returncode': proc.returncode, 'output': text}


def file_digest(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def installed_identity():
    """Only the root identity and BLS files; no changing runtime log counters."""
    return {'root': json.loads(output(['findmnt', '-J', '-o', 'FSTYPE,FSROOT,UUID', '/']))['filesystems'][0],
            'entries': {path.name: file_digest(path) for path in Path('/boot/loader/entries').glob('*.conf')}}


def subvolume(path):
    fields = {}
    for line in output(['btrfs', 'subvolume', 'show', str(path)]).splitlines():
        key, sep, value = line.partition(':')
        if sep and key.strip() in ('UUID', 'Parent UUID', 'Subvolume ID'):
            fields[key.strip()] = value.strip()
    return fields



def root_identity():
    import platform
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
    import re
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
    import re
    rows = []
    for entry in boot_entries(top / 'boot/loader/entries', top):
        options = entry['fields'].get('options', [''])[0]
        profile = re.findall(r'(?:^|,)subvol=/?(@[^,\s]+)',
                            re.search(r'(?:^|\s)rootflags=([^\s]+)', options)[1])
        if profile and profile[0] in names:
            rows.append({'sha256': entry['sha256'], 'fields': entry['fields'], 'files': entry['files']})
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def live(action, request):
    """Operate only a named test-owned clone of an installed Flipper stock.

    The original profile is only given a uniquely named sentinel; its configuration,
    boot order and existing data are never rewritten. The host owns recovery.
    """
    import os
    import re
    import shutil
    token, kind = request['token'], request['kind']
    if not re.fullmatch('[a-f0-9]{32}', token) or kind not in ('Desktop', 'Minimal', 'Router'):
        raise ValueError('Invalid profile scenario identity')
    name = '@' + kind + '_FoTest_' + token
    if os.geteuid() != 0 or os.readlink('/proc/self/ns/mnt') == os.readlink('/proc/1/ns/mnt'):
        raise RuntimeError('Profile probe requires root in a private mount namespace')
    root = root_identity()
    device = 'UUID=' + root['uuid']
    original = request.get('original')
    if original and root['uuid'] != original['filesystem_uuid']:
        raise RuntimeError('DUT filesystem identity changed')
    with tempfile.TemporaryDirectory(prefix='fone-live-profiles-', dir='/run') as directory:
        top = Path(directory)
        write = action in ('create', 'seed', 'change', 'rollback', 'cleanup')
        output(['mount', '-t', 'btrfs', '-o', ('rw' if write else 'ro') + ',subvolid=5', device, directory])
        try:
            origin_name = root['fsroot'].removeprefix('/') if not original else original['name']
            origin = top / origin_name
            if original and subvolume(origin) != original['subvolume']:
                raise RuntimeError('Original profile subvolume identity changed')
            target = top / name
            installed = top / ('@' + kind)
            sentinel = origin / ('etc/fone-profile-origin-' + token)
            initial_names = list(request.get('original', {}).get('catalog', {}))

            def protected_profiles():
                return {path.name: {'config': guard(path), 'test_state': profile_state(path, token)}
                        for path in sorted({origin, installed})}

            def inspect(path):
                return {'name': path.name, 'subvolume': subvolume(path), 'release': os_release(path),
                        'hostname': (path / 'etc/hostname').read_text().strip(),
                        'state': profile_state(path, token),
                        'machine_id': (path / 'etc/machine-id').read_text().strip()}

            def runtime():
                current = root_identity()
                active = top / current['fsroot'].removeprefix('/')
                return {**current, 'profile': inspect(active),
                        'ssh_active': output(['systemctl', 'is-active', 'ssh.service']),
                        'default_target': output(['systemctl', 'get-default']),
                        'default_target_active': run_command(['systemctl', 'is-active', 'default.target'], check=False)['output'].strip(),
                        'system_running': run_command(['systemctl', 'is-system-running'], check=False)['output'].strip(),
                        'failed_units': output(['systemctl', '--failed', '--no-legend', '--plain', '--no-pager']),
                        'origin_sentinel': sentinel.read_text() if sentinel.exists() else None}

            if action == 'preflight':
                for tool in ('create-profile', 'create-snapshot', 'delete-profile', 'delete-snapshot', 'boot-profile'):
                    if not shutil.which(tool):
                        raise RuntimeError('Missing product tool: ' + tool)
                if '--profile' not in output(['create-snapshot', '--help']):
                    raise RuntimeError('Installed create-snapshot cannot target a profile')
                if not installed.is_dir():
                    raise RuntimeError('Shipped profile is not installed: @' + kind)
                stock_name = next(line.split('=', 1)[1] for line in (installed / 'etc/profile_origin').read_text().splitlines()
                                  if line.startswith('origin_stock_name='))
                if not re.fullmatch('@' + kind + r'_[0-9]+_stock', stock_name):
                    raise RuntimeError('Installed profile does not identify a shipped golden base')
                stock = top / '@stock-snapshots' / stock_name
                if output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true':
                    raise RuntimeError('Shipped golden base is not read-only')
                if not (stock / 'usr/lib/systemd/systemd').is_file():
                    raise RuntimeError('Golden base is not a bootable systemd product root')
                if target.exists() or sentinel.exists():
                    raise RuntimeError('Test-owned paths already exist')
                base = runtime()
                catalog = inventory(top)
                return {'name': origin_name, 'filesystem_uuid': root['uuid'],
                        'subvolume': subvolume(origin), 'guard': protected_profiles(), 'runtime': base,
                        'catalog': catalog, 'entries': canonical_entries(top, catalog),
                        'source': '@stock-snapshots/' + stock_name,
                        'stock_subvolume': subvolume(stock), 'stock_release': os_release(stock),
                        'stock_kernels': sorted(p.name for p in (stock / 'usr/lib/modules').iterdir() if (p / 'vmlinuz').is_file()),
                        'stock_default_target': str((stock / 'etc/systemd/system/default.target').readlink()).split('/')[-1],
                        'name_new': name}
            if not original:
                raise ValueError('Missing original profile receipt')
            if action == 'create':
                if root['fsroot'] != '/' + original['name'] or target.exists() or sentinel.exists():
                    raise RuntimeError('Creation must start from the original root with absent test paths')
                sentinel.write_text('original-' + token + '\n')
                output(['create-profile', '-y', original['source'], name])
                return inspect(target)
            if action in ('seed', 'change'):
                if root['fsroot'] != '/' + name or subvolume(target)['UUID'] != request['target_uuid']:
                    raise RuntimeError('Refusing data changes outside the booted owned profile')
                folder = Path('/') / ('etc/fone-profile-state-' + token)
                if action == 'seed':
                    folder.mkdir(mode=0o700)
                    (folder / 'changed.conf').write_text('before-' + token + '\n')
                    (folder / 'removed.conf').write_text('keep-' + token + '\n')
                    prior = inventory(top)
                    output(['create-snapshot', '-y', '--profile', name, 'fone-' + token])
                    added = set(inventory(top)) - set(prior)
                    if len(added) != 1:
                        raise RuntimeError('Snapshot command did not create one restore point')
                    snapshot = added.pop()
                    if not snapshot.startswith('@snapshots/' + name + '_') or not snapshot.endswith('_fone-' + token):
                        raise RuntimeError('Unexpected restore-point identity')
                    return {'runtime': runtime(), 'snapshot': snapshot, 'snapshot_subvolume': subvolume(top / snapshot),
                            'snapshot_readonly': output(['btrfs', 'property', 'get', str(top / snapshot), 'ro']) == 'ro=true'}
                (folder / 'changed.conf').write_text('after-' + token + '\n')
                (folder / 'removed.conf').unlink()
                (folder / 'added.conf').write_text('added-' + token + '\n')
                output(['hostnamectl', 'set-hostname', 'fone-' + kind.lower() + '-' + token[:8]])
                output(['sync'])
                return runtime()
            if action == 'runtime':
                return runtime()
            if action == 'rollback':
                if root['fsroot'] != '/' + original['name']:
                    raise RuntimeError('Rollback must run from the original root, with clone unmounted')
                snapshot = request['snapshot']
                if not snapshot.startswith('@snapshots/' + name + '_') or not snapshot.endswith('_fone-' + token):
                    raise RuntimeError('Refusing a restore point outside this scenario')
                if subvolume(top / snapshot) != request['snapshot_subvolume']:
                    raise RuntimeError('Restore-point identity changed')
                if subvolume(target)['UUID'] != request['target_uuid']:
                    raise RuntimeError('Profile being rolled back was replaced unexpectedly')
                output(['create-profile', '-y', '--no-keep', snapshot, name])
                return inspect(target)
            if action == 'cleanup':
                if root['fsroot'] != '/' + original['name'] or subvolume(origin) != original['subvolume']:
                    raise RuntimeError('Cleanup requires the exact original mounted profile')
                # A reboot can leave no source test directory. Never recursively delete roots.
                if target.exists():
                    output(['delete-profile', '-y', name])
                for path in inventory(top):
                    if path.startswith('@snapshots/' + name + '_') and path.endswith('_fone-' + token):
                        output(['delete-snapshot', '-y', path])
                    elif path.startswith(name + '_old_'):
                        output(['delete-profile', '-y', path])
                if sentinel.exists():
                    if sentinel.read_text() != 'original-' + token + '\n':
                        raise RuntimeError('Original profile sentinel was changed')
                    sentinel.unlink()
                return {'runtime': runtime(), 'guard': protected_profiles(), 'catalog': inventory(top),
                        'entries': canonical_entries(top, initial_names)}
            raise ValueError('Unknown real profile action: ' + action)
        finally:
            output(['umount', directory])


if __name__ == '__main__':
    import sys
    try:
        if len(sys.argv) == 1:
            value = snapshot()
        elif len(sys.argv) == 3 and sys.argv[1] == 'live':
            value = live(sys.argv[2], json.load(sys.stdin))
        else:
            raise ValueError('Unexpected profile probe arguments')
        print(json.dumps(value if len(sys.argv) == 1 else {'status': 'passed', 'value': value}))
    except Exception as error:
        print(json.dumps({'status': 'failed', 'error': type(error).__name__ + ': ' + str(error)}))
        raise SystemExit(1)
