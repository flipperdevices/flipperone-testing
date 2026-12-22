#!/usr/bin/env python3
"""Live update observations using shipped profile tools and published rootfs packs."""
import functools
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import hashlib
import http.server
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import sys
import tempfile
import threading
import time

if __package__:
    from tests.linux.profiles import live_agent as profile
    from fone_testing.platforms.linux.remote import profiles as device
else:
    import live_agent as profile
    import profiles as device

SERVER = 'https://dl-linux-images.flipp.dev/rootfs/'
UPDATE_BUDGET = 1500
SCRATCH = '/var/tmp'
LOCK = '/run/flipper-btrfs.lock'


def state_path(s):
    return s.origin / ('etc/fone-user-update-' + s.token)


def read_state(s):
    path = state_path(s) / 'state.json'
    return json.loads(path.read_text()) if path.exists() else {}


def write_state(s, value):
    directory = state_path(s)
    directory.mkdir(mode=0o700, exist_ok=True)
    temporary = directory / 'state.tmp'
    temporary.write_text(json.dumps(value))
    temporary.replace(directory / 'state.json')


def protect_stocks(s):
    # The shipped updater prunes by numeric build, retaining every stock kind
    # of a build referenced by a profile or restore point. Keep one real,
    # stopped product profile per pre-existing build until every updater ends.
    builds = {}
    for name in sorted(s.original['catalog']):
        match = re.fullmatch(r'@stock-snapshots/@[A-Za-z0-9_-]+_([0-9]+)_stock', name)
        if match:
            builds.setdefault(match[1], name)
    for build, source in builds.items():
        name = s.name + '_keep_' + build
        if (s.top / name).exists():
            raise RuntimeError('Stock protection profile already exists')
        device.output(['create-profile', '-y', source, name], timeout=device.SLOW)
        origin = (s.top / name / 'etc/profile_origin').read_text().splitlines()
        if 'origin_stock_name=' + Path(source).name not in origin:
            raise RuntimeError('Protection profile does not reference the original stock')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def describe(path):
    return {'name': path.name, 'subvolume': device.subvolume(path), 'build': device.profile_build(path),
            'default_target': (path / 'etc/systemd/system/default.target').readlink().name,
            'kernels': sorted(p.name for p in (path / 'usr/lib/modules').iterdir()
                              if (p / 'vmlinuz').is_file())}


def connections(path):
    directory = path / 'etc/NetworkManager/system-connections'
    result = {}
    for entry in sorted(directory.glob('*.nmconnection')):
        if entry.is_symlink() or not entry.is_file():
            raise RuntimeError('Expected a regular NetworkManager connection file')
        result[entry.name] = digest(entry)
    return result


def home_file(s):
    username = s.request['username']
    if not re.fullmatch('[a-z_][a-z0-9_-]*', username):
        raise ValueError('Invalid test account')
    home = device.ROOT / 'home' / username
    if Path(pwd.getpwnam(username).pw_dir) != home:
        raise RuntimeError('Test account passwd home differs from the supported product home')
    if not home.is_dir() or home.is_symlink():
        raise RuntimeError('Expected an existing product home directory')
    return home / ('fone-update-' + s.token + '.txt')


def desktop_file(s):
    directory = home_file(s).parent / '.config'
    path = directory / 'kdeglobals'
    if directory.is_symlink() or path.is_symlink():
        raise RuntimeError('Expected regular shared desktop configuration')
    return path


def seed_desktop(s):
    path = desktop_file(s)
    state = read_state(s)
    if 'desktop' in state:
        raise RuntimeError('Desktop fixture was already seeded')
    saved = {'exists': path.exists(), 'directory_exists': path.parent.exists()}
    if path.exists():
        info = path.stat()
        saved.update(sha256=digest(path), mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid)
        shutil.copy2(path, state_path(s) / 'kdeglobals.original')
    state['desktop'] = saved
    write_state(s, state)  # Recovery receipt precedes the first shared-home write.
    device.output(['sudo', '-n', '-H', '-u', s.request['username'], 'kwriteconfig6',
                    '--file', 'kdeglobals', '--group', 'KDE', '--key', 'SingleClick', '--type', 'bool', 'true'])


def restore_desktop(s):
    saved = read_state(s).get('desktop')
    if saved is None:
        return True
    path = desktop_file(s)
    if saved['exists']:
        backup = state_path(s) / 'kdeglobals.original'
        if digest(backup) != saved['sha256']:
            raise RuntimeError('Original desktop configuration backup changed')
        shutil.copy2(backup, path)
        os.chmod(path, saved['mode'])
        os.chown(path, saved['uid'], saved['gid'])
        if digest(path) != saved['sha256']:
            raise RuntimeError('Original desktop configuration was not restored')
    else:
        path.unlink(missing_ok=True)
        if not saved['directory_exists'] and path.parent.exists() and not any(path.parent.iterdir()):
            path.parent.rmdir()
    return True


def entry_fingerprints(s):
    result = {}
    for path in sorted((s.top / 'boot/loader/entries').glob('*.conf')):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError('Expected regular boot entries')
        result[path.name] = digest(path)
    return result


def observation(s):
    runtime = profile.runtime(s)
    active = s.top / runtime['fsroot'].removeprefix('/')
    fixture = home_file(s)
    wifi = device.output(['nmcli', '-t', '-f', 'UUID,TYPE', 'connection', 'show', '--active'])
    active_wifi = sorted(row.split(':', 1)[0] for row in wifi.splitlines()
                         if row.endswith(':802-11-wireless'))
    return {'runtime': runtime, 'config': profile.profile_state(active, s.token),
            'home_sha256': digest(fixture) if fixture.is_file() else None,
            'desktop_single_click': device.output([
                'sudo', '-n', '-H', '-u', s.request['username'], 'kreadconfig6',
                '--file', 'kdeglobals', '--group', 'KDE', '--key', 'SingleClick', '--default', 'false']),
            'saved_connection_uuid': device.output(['nmcli', '-g', 'connection.uuid', 'connection',
                                                   'show', 'fone-update-' + s.token]),
            'connections': connections(active), 'active_wifi': active_wifi,
            'entries': entry_fingerprints(s),
            'catalog': profile.inventory(s.top)}


def preflight(s):
    for key in ('source_build', 'target_build'):
        if not isinstance(s.request.get(key), str) or not re.fullmatch('[1-9][0-9]*', s.request[key]):
            raise ValueError('Source and target builds must be positive numeric rootfs builds')
    if int(s.request['source_build']) >= int(s.request['target_build']):
        raise ValueError('The release source build must be older than the target build')
    for tool in ('update-profile', 'nmcli', 'curl', 'kreadconfig6', 'kwriteconfig6', 'ssh-keygen'):
        if not shutil.which(tool):
            raise RuntimeError('Missing product update tool: ' + tool)
    if not Path('/sys/fs/cgroup/cgroup.controllers').is_file():
        raise RuntimeError('Tracked user-update probes require cgroup v2')
    value = profile.preflight(s)
    stock = s.top / '@stock-snapshots' / s.kind.stock_name(s.request['source_build'])
    value['bootstrap_source'] = value['source']
    value['source'] = '@stock-snapshots/' + stock.name
    value['bootstrap_needed'] = not stock.exists()
    if not value['bootstrap_needed']:
        source_stock(s, stock)
    if s.request.get('managed'):
        rows = json.loads(device.output(['ip', '-j', 'address', 'show']))
        links = [row for row in rows if any(a.get('local') == s.request['ssh_address']
                 for a in row.get('addr_info', []))]
        if len(links) != 1:
            raise RuntimeError('Cannot identify the leased SSH network interface')
        value['network_link'] = {'ifname': links[0]['ifname'], 'address': links[0].get('address')}
    value['host_keys'] = public_host_keys(s.origin)
    value['update_guard'] = connections(s.origin)
    value['entry_names'] = entry_fingerprints(s)
    if home_file(s).exists():
        raise RuntimeError('Owned update home fixture already exists')
    if state_path(s).exists():
        raise RuntimeError('Owned update recovery state already exists')
    desktop_file(s)
    return value


def source_stock(s, stock):
    if device.output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true':
        raise RuntimeError('Selected release stock must be read-only')
    value = describe(stock)
    if value['build'] != s.request['source_build']:
        raise RuntimeError('Release stock identity differs from the selected source build')
    return value


def create(s):
    stock = s.top / s.original['source']
    bootstrap_needed = s.original['bootstrap_needed']
    if bootstrap_needed:
        # Bootstrap only an owned, stopped clone. The measured update starts
        # later from a new pristine release clone and never uses --force.
        bootstrap = profile.Scenario(
            {**s.request, 'original': {**s.original, 'source': s.original['bootstrap_source']}}, s.root, s.top)
        profile.create(bootstrap)
    else:
        profile.create(s)
    # The original sentinel now exists even if protection setup fails halfway.
    write_state(s, {})
    protect_stocks(s)
    if bootstrap_needed:
        source = s.request['source_build']
        with device.update_index(source, s.request.get('source_manifest_url')) as prefix:
            device.output([*prefix, 'update-profile', '--progress', '--force', source, s.name],
                          timeout=UPDATE_BUDGET)
        source_stock(s, stock)
        device.output(['delete-profile', '-y', s.name], timeout=device.SLOW)
        for name in profile.inventory(s.top):
            if name.startswith(s.name + '_old_'):
                device.output(['delete-profile', '-y', name], timeout=device.SLOW)
        if s.sentinel.read_text() != 'original-' + s.token + '\n':
            raise RuntimeError('Bootstrap changed the original sentinel')
    release = source_stock(s, stock)
    if bootstrap_needed:
        profile.create(s, preserve_sentinel=True)
    # The clone needs the same network on the same hardware to survive a handover.
    for name in connections(s.origin):
        destination = s.target / 'etc/NetworkManager/system-connections' / name
        shutil.copyfile(s.origin / 'etc/NetworkManager/system-connections' / name, destination)
        destination.chmod(0o600)
    created = describe(s.target)
    if created['subvolume']['Parent UUID'] != release['subvolume']['UUID']:
        raise RuntimeError('Pristine profile does not descend from the selected release stock')
    return {**created, 'source_stock': release}


def seed(s):
    # This real snapshot also retains a reference to the release stock while the
    # updater prunes stocks no remaining profile/restore point is built from.
    result = profile.seed(s)
    expected = {'changed.conf': 'before-' + s.token + '\n',
                'removed.conf': 'keep-' + s.token + '\n', 'added.conf': None}
    if profile.profile_state(s.target, s.token) != expected:
        raise RuntimeError('Source configuration did not retain the exact seeded token values')
    seed_desktop(s)
    device.output(['nmcli', 'connection', 'add', 'type', 'ethernet', 'ifname', '*',
                    'con-name', 'fone-update-' + s.token, 'connection.autoconnect', 'no'])
    fixture = home_file(s)
    with fixture.open('x', encoding='utf-8') as stream:
        stream.write('user update data ' + s.token + '\n')
    owner = fixture.parent.stat()
    os.chown(fixture, owner.st_uid, owner.st_gid)
    result['observation'] = observation(s)
    return result


def public_host_keys(path):
    directory = path / 'etc/ssh'
    if directory.is_symlink() or any(p.is_symlink() for p in directory.glob('ssh_host_*')):
        raise RuntimeError('Expected regular profile SSH host key files')
    keys = []
    for public in sorted(directory.glob('ssh_host_*_key.pub')):
        fields = public.read_text().split()
        if len(fields) < 2 or not re.fullmatch('[A-Za-z0-9+/=]+', fields[1]):
            raise RuntimeError('Invalid profile SSH public host key')
        keys.append(' '.join(fields[:2]))
    if not keys:
        raise RuntimeError('No profile SSH public host keys available before boot')
    return keys


def prepare_boot(s):
    name, identity = s.request['boot_profile'], s.request['boot_uuid']
    if name not in (s.name, s.original['name']):
        raise RuntimeError('Boot key request is outside the owned scenario')
    path = s.top / name
    if (device.subvolume(s.origin) != s.original['subvolume']
            or device.subvolume(path)['UUID'] != identity):
        raise RuntimeError('Boot key request profile identity changed')
    directory = path / 'etc/ssh'
    if directory.is_symlink() or any(p.is_symlink() for p in directory.glob('ssh_host_*')):
        raise RuntimeError('Expected regular profile SSH host key files')
    if name == s.name:
        # Generate missing host keys on the DUT before the first boot, then
        # authenticate their PUBLIC halves through the currently trusted root.
        device.output(['ssh-keygen', '-A', '-f', str(path)], timeout=device.SLOW)
    return {'subvolume_uuid': identity, 'host_keys': public_host_keys(path)}



def update(s):
    profile.require_booted_clone(s)
    argv = ['update-profile', '--progress', s.request['target_build'], s.name]
    result = device.run_command(argv, timeout=UPDATE_BUDGET, check=False)
    result['argv'] = argv
    stock = s.top / '@stock-snapshots' / s.kind.stock_name(s.request['target_build'])
    expected = None
    if stock.exists():
        if device.output(['btrfs', 'property', 'get', str(stock), 'ro']) != 'ro=true':
            raise RuntimeError('Target stock is not read-only')
        expected = describe(stock)
        if expected['build'] != s.request['target_build']:
            raise RuntimeError('Target stock identity differs from the pinned build')
    return {'command': result, 'target': describe(s.target), 'stock': expected, 'observation': observation(s)}


def metadata(url):
    # Retry only transient GET failures. Each attempt has its own stdout, so a
    # partial timed-out response cannot be prepended to the next JSON document.
    for attempt in range(3):
        reply = device.run_command(
            ['curl', '-fsSL', '--connect-timeout', '10', '--max-time', '10', url],
            timeout=12, check=False)
        if reply['returncode'] == 0:
            return json.loads(reply['stdout'])
        if reply['returncode'] not in {5, 6, 7, 18, 28, 52, 55, 56, 92} or attempt == 2:
            raise RuntimeError(f"curl exited {reply['returncode']}: {reply['stderr']}")
        time.sleep(1)


def catalog_manifest(url):
    try:
        return metadata(url)
    except RuntimeError as error:
        # The directory index may outlive a retired/incomplete publication.
        # Only an explicit HTTP 404 is skippable; auth, transport and malformed
        # manifest errors must still fail instead of changing the test oracle.
        if re.search(r'returned error:\s*404\b', str(error)):
            return None
        raise RuntimeError('Cannot read published manifest ' + url + ': ' + str(error)) from error


CATALOG_BUDGET = 180


def published_builds():
    # The directory index has no build numbers. Resolve it in bounded parallel
    # batches, without a recency cutoff. At most eight requests remain on
    # cancellation, each bounded by three 12-second attempts and two 1-second
    # delays, reserving over 1200 s for package download and rejection.
    deadline = time.monotonic() + CATALOG_BUDGET
    listing = metadata(SERVER + 'manifest.json')
    urls = []
    for entry in sorted(listing['directories'], key=lambda row: row['mtime'], reverse=True):
        name = entry['name']
        if not re.fullmatch('[A-Za-z0-9_=.-]+/', name):
            raise RuntimeError('Unexpected rootfs artifact directory')
        urls.append(SERVER + name)
    queue = iter(urls)
    executor = ThreadPoolExecutor(max_workers=8)
    pending = {}
    result = []
    def submit():
        url = next(queue, None)
        if url is not None:
            pending[executor.submit(catalog_manifest, url + 'manifest.json')] = url
    try:
        for _ in range(8):
            submit()
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Rootfs catalog lookup exceeded its reserved time budget')
            done, _ = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                raise RuntimeError('Rootfs catalog lookup exceeded its reserved time budget')
            for future in done:
                url = pending.pop(future)
                manifest = future.result()
                if manifest is not None:
                    result.append((url, manifest))
                submit()
        return result
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def invalid_candidate(s):
    # An already installed stock skips download entirely. Select a real missing
    # build from the target's channel independently of the positive target's
    # upper bound. A pinned adjacent target may already be fully installed.
    target_channel = None
    candidates = []
    for url, manifest in published_builds():
        number = str(manifest['build']['number'])
        channel = next(row['branch'] for row in manifest['sourcestamps'] if row['codebase'] == 'buildscripts')
        if number == s.request['target_build']:
            target_channel = channel
        if int(number) <= int(s.request['source_build']):
            continue
        stocks = s.top / '@stock-snapshots'
        if (stocks / s.kind.stock_name(number)).exists():
            continue
        files = {row['path']: row for row in manifest['files']}
        base = device.Profile.BASE
        increment = s.kind.pack_name(number)
        pack = increment if (stocks / base.stock_name(number)).exists() else base.pack_name(number)
        if not {increment, pack} <= files.keys():
            continue
        candidate = (url, manifest, files[pack])
        if number == s.request['target_build']:
            return candidate
        candidates.append((int(number), channel, candidate))
    eligible = [row for row in candidates if row[1] == target_channel]
    if eligible:
        return max(eligible, key=lambda row: row[0])[2]
    raise RuntimeError('No missing published update build is available for the invalid-package case')


def reject(s):
    profile.require_booted_clone(s)
    url, manifest, pack = invalid_candidate(s)
    state = read_state(s)
    state['rejection_build'] = str(manifest['build']['number'])
    write_state(s, state)
    with tempfile.TemporaryDirectory(prefix='fone-update-invalid-', dir=SCRATCH) as directory:
        root = Path(directory)
        mirror = root / 'build'
        mirror.mkdir()
        payload = mirror / pack['path']
        device.output(['curl', '-fsSL', '--connect-timeout', '10', '--max-time', '900',
                        '-o', str(payload), url + pack['path']], timeout=910)
        if payload.stat().st_size != pack['size'] or digest(payload) != pack['sha256']:
            raise RuntimeError('Original published package did not match its manifest')
        # An empty Zstandard skippable frame changes the SHA-256 without breaking receive.
        with payload.open('ab') as stream:
            stream.write(bytes.fromhex('50 2a 4d 18 00 00 00 00'))
        invalid_sha256 = digest(payload)
        files = [{**entry, 'size': payload.stat().st_size} if entry['path'] == pack['path'] else entry
                 for entry in manifest['files']]
        (mirror / 'manifest.json').write_text(json.dumps({**manifest, 'files': files}))
        # The booted source can predate the switch from the artifact list to the update index.
        (root / 'manifest.json').write_text(json.dumps({'directories': [
            {'name': 'build/', 'mtime': manifest['build']['timestamp']}]}))
        served = threading.Event()

        class Mirror(http.server.SimpleHTTPRequestHandler):
            def copyfile(self, source, outputfile):
                super().copyfile(source, outputfile)
                if self.path == '/build/' + pack['path']:
                    served.set()

        handler = functools.partial(Mirror, directory=str(root))
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                before = observation(s)
                base = f'http://127.0.0.1:{server.server_port}/'
                build = str(manifest['build']['number'])
                with device.update_index(build, base + 'build/manifest.json') as prefix:
                    argv = [*prefix, 'FLIPPER_UPDATE_URL=' + base, 'update-profile', '--progress', build, s.name]
                    result = device.run_command(argv, timeout=300, check=False)
                result['argv'] = argv
                after = observation(s)
            finally:
                server.shutdown()
                thread.join(timeout=5)
        return {'command': result, 'before': before, 'after': after,
                'manifest': manifest, 'manifest_url': url + 'manifest.json',
                'package': pack, 'corrupt_sha256': invalid_sha256,
                'target_build': build, 'package_served': served.is_set()}


def require_original(s):
    if (s.root['fsroot'] != '/' + s.original['name']
            or device.subvolume(s.origin) != s.original['subvolume']):
        raise RuntimeError('Cleanup requires the exact original mounted profile')
    if not s.sentinel.is_file() or s.sentinel.read_text() != 'original-' + s.token + '\n':
        raise RuntimeError('Original profile sentinel was changed or missing')


def added_stocks(s, catalog):
    additions = set(catalog) - set(s.original['catalog'])
    builds = {s.request['source_build'], s.request['target_build']}
    rejected = read_state(s).get('rejection_build')
    if rejected is not None:
        if not re.fullmatch('[1-9][0-9]*', rejected) or not (
                int(s.request['source_build']) < int(rejected)):
            raise RuntimeError('Unexpected recorded rejection build')
        builds.add(rejected)
    expected = {'@stock-snapshots/' + kind.stock_name(build)
                for build in builds for kind in (device.Profile.DESKTOP, device.Profile.BASE)}
    return sorted(additions & expected)


def cleanup_plan(s):
    require_original(s)
    catalog = profile.inventory(s.top)
    owned = sorted(name for name in catalog if name == s.name or name.startswith(s.name + '_old_')
                   or profile.owned_snapshot(s, name)
                   or re.fullmatch(re.escape(s.name) + r'_keep_[0-9]+', name))
    stocks = added_stocks(s, catalog)
    # One complete product-tool allowance per deletion, plus bounded queries,
    # desktop restoration, boot-entry verification and mount shutdown.
    return {'owned': owned, 'stocks': stocks, 'budget': 180 + device.SLOW * (len(owned) + len(stocks))}


def verify_cleanup(s, result):
    if entry_fingerprints(s) != s.original['entry_names']:
        raise RuntimeError('Complete boot entry catalog differs after cleanup; recovery receipts retained')
    if (result['guard'] != s.original['guard'] or result['catalog'] != s.original['catalog']
            or result['entries'] != s.original['entries'] or result['update_guard'] != s.original['update_guard']):
        raise RuntimeError('Protected state differs after user-update cleanup; recovery receipts retained')


def restore_home(s):
    require_original(s)
    restored = restore_desktop(s)
    fixture = home_file(s)
    if fixture.is_symlink():
        raise RuntimeError('Owned home fixture was replaced with a symlink')
    fixture.unlink(missing_ok=True)
    return {'desktop_restored': restored, 'home_fixture_removed': not fixture.exists()}


def cleanup(s):
    require_original(s)
    # Shared home is restored even if an owned profile cannot be deleted.
    # Neither failure may discard the durable recovery receipt or sentinel.
    errors = []
    result = {}
    try:
        result.update(restore_home(s))
    except Exception as error:
        errors.append('shared home: ' + str(error))
    try:
        planned = s.request.get('cleanup_plan')
        if planned is not None and planned != cleanup_plan(s):
            raise RuntimeError('Cleanup workload changed after its allowance was reserved')
        result.update(profile.cleanup(s, preserve_sentinel=True))
    except Exception as error:
        errors.append('profiles: ' + str(error))
    if errors:
        raise RuntimeError('; '.join(errors))
    for name in profile.inventory(s.top):
        if re.fullmatch(re.escape(s.name) + r'_keep_[0-9]+', name):
            device.output(['delete-profile', '-y', name], timeout=device.SLOW)
    # Our return boot spends a try when the original image cannot bless its
    # boot. Restore only the original filenames of byte-identical entries.
    # Health observations retain the failed units from the measured boot.
    entries = s.top / 'boot/loader/entries'
    with open(LOCK, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name, expected in s.original['entry_names'].items():
            destination = entries / name
            if destination.exists():
                if digest(destination) != expected:
                    raise RuntimeError('An original boot entry was modified')
                continue
            matches = [path for path in entries.glob('*.conf') if digest(path) == expected]
            if len(matches) != 1:
                raise RuntimeError('Cannot restore an original boot entry filename unambiguously')
            matches[0].rename(destination)
    # Successful updates may leave newly fetched golden bases after deleting
    # the test clone. Remove only this target's additions, after checking that
    # no surviving profile or restore point refers to them.
    for name in added_stocks(s, profile.inventory(s.top)):
        for root in list(s.top.glob('@*')) + list((s.top / '@snapshots').glob('*')):
            origin = root / 'etc/profile_origin'
            if origin.is_file() and ('origin_stock_name=' + Path(name).name) in origin.read_text().splitlines():
                raise RuntimeError('A surviving profile still uses a test-added stock')
        device.output(['delete-snapshot', '-y', name], timeout=device.SLOW)
    result['update_guard'] = connections(s.origin)
    result['catalog'] = profile.inventory(s.top)
    verify_cleanup(s, result)
    if state_path(s).exists():
        shutil.rmtree(state_path(s))
    s.sentinel.unlink()
    if 'runtime' in result:
        result['runtime']['origin_sentinel'] = None
    return result


def main(argv, request):
    try:
        action = argv[1]
        profile.validate_token(request)
        device.require_private_root()
        budget = UPDATE_BUDGET + 100 if action in ('create', 'update', 'reject') else device.LIVE_BUDGET
        if action == 'cleanup':
            budget = request['cleanup_plan']['budget']
            if not isinstance(budget, int) or budget < 180:
                raise ValueError('Missing or invalid cleanup workload allowance')
        device.start_budget(budget)
        root = device.root_identity()
        original = request.get('original')
        if original and root['uuid'] != original['filesystem_uuid']:
            raise RuntimeError('DUT filesystem changed')
        actions = {'preflight': preflight, 'create': create, 'seed': seed, 'update': update,
                   'reject': reject, 'prepare_boot': prepare_boot, 'observe': observation, 'cleanup_plan': cleanup_plan, 'restore_home': restore_home, 'cleanup': cleanup}
        if action in ('runtime', 'rollback', 'change'):
            work = lambda s: profile.perform(action, s)
        else:
            work = actions[action]
        value = device.on_top_level('UUID=' + root['uuid'], action in ('create', 'seed', 'reject', 'prepare_boot', 'restore_home', 'cleanup'),
                                     'fone-user-update-', lambda top: work(profile.Scenario(request, root, top)))
        return 0, {'status': 'passed', 'value': value}
    except Exception as error:
        return 1, profile.failure_reply(error)


if __name__ == '__main__':
    # SSH forwards stdout/stderr independently. Keep diagnostics and the final
    # JSON reply on one channel so a late stderr packet cannot break framing.
    sys.stderr = sys.stdout
    if len(sys.argv) > 2:
        with open(sys.argv[2]) as request_file:
            request = json.load(request_file)
    else:
        request = json.load(sys.stdin)
    code, reply = main(sys.argv, request)
    print(json.dumps(reply))
    raise SystemExit(code)
