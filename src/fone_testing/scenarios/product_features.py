#!/usr/bin/env python3
"""Bounded on-device probes for the shipped panel, its apps and the TV Media Box service (stdlib only)."""
from contextlib import contextmanager
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import tomllib
import urllib.request


# Actions of the running scenario, returned to the host as its report steps.
JOURNAL = []


@contextmanager
def step(title):
    """Record one action and its outcome; the scenario's control flow is unchanged."""
    row = {'title': title, 'status': 'passed'}
    JOURNAL.append(row)
    began = time.monotonic()
    try:
        yield
    except BaseException as error:
        row['status'] = 'failed'
        row['error'] = (type(error).__name__ + ': ' + str(error))[:300]
        raise
    finally:
        row['seconds'] = round(time.monotonic() - began, 3)


def command(*argv, timeout=15):
    return subprocess.check_output(argv, timeout=timeout, stderr=subprocess.STDOUT).decode().strip()


def finish_cleanup(pending, cleanup):
    """Run cleanup from ``finally`` without replacing the scenario's own failure.

    With no scenario failure a cleanup error is the verdict. Otherwise it is kept
    as diagnostics of the original exception, which continues to propagate.
    """
    try:
        cleanup()
    except Exception as error:
        if pending is None:
            raise
        pending.fone_diagnostics = {**(getattr(pending, 'fone_diagnostics', None) or {}),
                                    'cleanup_error': type(error).__name__ + ': ' + str(error)}


class HelloAppCloseTimeout(RuntimeError):
    """The hosted app processes stayed alive after Close."""


class Panel:
    def __init__(self, port=8899):
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError('Invalid localhost panel port')
        self.port = port

    def request(self, path, body=None, *, json_response=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.port,
                                                timeout=90 if path == '/apps/install' else 12)
        try:
            connection.request('GET' if body is None else 'POST', path,
                               None if body is None else json.dumps(body),
                               {'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024 or response.status != 200:
                raise RuntimeError(f'Unexpected HTTP response for {path}: {response.status}')
            return json.loads(data) if json_response else data.decode()
        finally:
            connection.close()

    def installed_apps(self):
        return self.request('/apps.json')['installed']

    def install_app(self, path):
        return self.request('/apps/install', {'path': path})

    def run_app(self, key):
        return self.request('/apps/run', {'key': key})

    def remove_app(self, key):
        return self.request('/apps/remove', {'key': key})

    def press_key(self, key):
        try:
            self.request('/input', {'key': key, 'down': True}, json_response=False)
        finally:
            self.request('/input', {'key': key, 'down': False}, json_response=False)

    def frame(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request('GET', '/stream')
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError('Panel stream did not return HTTP 200')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                header = response.read(8)
                if len(header) != 8:
                    raise RuntimeError('Truncated panel frame header')
                x, y, width, height = struct.unpack('<4H', header)
                if not width and not height:
                    continue
                if (x, y, width, height) != (0, 0, 256, 144):
                    raise RuntimeError(f'Unexpected panel frame region: {(x,y,width,height)}')
                pixels = response.read(width * height)
                if len(pixels) != width * height:
                    raise RuntimeError('Truncated panel pixels')
                return {'width': width, 'height': height, 'bytes': len(pixels),
                        'sha256': hashlib.sha256(pixels).hexdigest(),
                        'distinct_greys': len(set(pixels))}
            raise RuntimeError('Panel sent only heartbeats, no rendered frame')
        finally:
            connection.close()


def service_environment():
    pid = int(command('systemctl', 'show', 'flipctl.service', '--property=MainPID', '--value'))
    if pid <= 0:
        raise RuntimeError('flipctl.service has no live main process')
    proc = Path('/proc') / str(pid)
    owner = proc.stat().st_uid
    env = {}
    for item in (proc / 'environ').read_bytes().split(b'\0'):
        name, separator, value = item.partition(b'=')
        if separator and name in (b'HOME', b'XDG_DATA_HOME', b'XDG_CACHE_HOME', b'XDG_RUNTIME_DIR', b'FLIPCTL_APPS_URL'):
            env[name.decode()] = value.decode()
    home = Path(env.get('HOME', pwd.getpwuid(owner).pw_dir))
    return owner, home, env


def ipc_ping():
    with step('Send ping to the FlipCTL desktop IPC socket and read the reply'):
        uid, _, env = service_environment()
        path = str(Path(env.get('XDG_RUNTIME_DIR', '/run/user/' + str(uid))) / 'flipctl.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(path)
            client.sendall(b'ping\n')
            answer = client.recv(256).decode().strip()
    with step('Read the flipctl.service activity state'):
        active = command('systemctl', 'is-active', 'flipctl.service')
    return {'reply': answer, 'service_active': active}


def remote_frame(panel):
    with step('Read one rendered frame from the remote panel stream'):
        return panel.frame()


def app_remove(panel):
    """Discover and remove only a uniquely owned script, preserving an adjacent file."""
    uid, home, env = service_environment()
    token = 'qa-' + uuid.uuid4().hex
    folder = home / 'Apps' / token
    key = token + '-probe'
    data = Path(env.get('XDG_DATA_HOME', str(home / '.local/share'))) / 'flipctl/apps' / key
    cache = Path(env.get('XDG_CACHE_HOME', str(home / '.cache'))) / 'flipctl/bundles' / key
    sentinel = folder / 'executed'
    script = folder / 'probe.fap.py'
    neighbor = folder / 'keep.txt'
    owned = (folder, data, cache)
    created_parents = []
    if any(path.exists() for path in owned):
        raise RuntimeError('Unique app fixture already exists')
    try:
        with step('Create a test-owned user app with its data, cache and an adjacent file'):
            for path in owned:
                missing = []
                parent = path
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for parent in reversed(missing):
                    parent.mkdir(mode=0o755)
                    os.chown(parent, uid, pwd.getpwuid(uid).pw_gid)
                    created_parents.append(parent)
            script.write_text('# /// flipctl\n# name = "QA discovery fixture"\n# ///\n'
                              'from pathlib import Path\nPath(' + repr(str(sentinel)) + ').touch()\n')
            neighbor.write_bytes(b'preserve unrelated app folder content\n')
            for path in (script, neighbor):
                os.chown(path, uid, -1)
            for path in (data, cache):
                (path / 'owned-marker').write_bytes(b'owned app state')
        with step('List the installed apps through the app manager'):
            found = [item for item in panel.installed_apps() if item['key'] == key]
        with step('Remove the app through the app manager'):
            removed = panel.remove_app(key)
        with step('List the installed apps again and inspect the app, data, cache and adjacent files'):
            after = panel.installed_apps()
            return {'discovered': found, 'remove': removed,
                    'listed_after': any(item['key'] == key for item in after),
                    'file_removed': not script.exists(), 'data_removed': not data.exists(),
                    'cache_removed': not cache.exists(), 'executed_during_discovery': sentinel.exists(),
                    'neighbor_preserved': neighbor.read_bytes() == b'preserve unrelated app folder content\n'}
    finally:
        with step('Delete the remaining fixture files'):
            for path in reversed(owned):
                if path.exists():
                    shutil.rmtree(path)
            for path in reversed(created_parents):
                if path.exists():
                    try:
                        path.rmdir()
                    except OSError:
                        pass  # Preserve a parent another actor has populated.


def app_unknown(panel):
    key = 'qa-missing-' + uuid.uuid4().hex
    with step('List the installed apps through the app manager'):
        before = app_inventory(panel.installed_apps())
    with step('Request run and uninstall of an app key that does not exist'):
        answers = {'run': panel.run_app(key), 'remove': panel.remove_app(key)}
    with step('List the installed apps again'):
        after = app_inventory(panel.installed_apps())
    return {'answers': answers, 'inventory_unchanged': before == after}


def app_inventory(rows):
    # Live app data/cache sizes may change without changing the installed apps.
    return sorted([{key: row.get(key) for key in ('key', 'name', 'runtime', 'location', 'shipped')}
                   for row in rows], key=lambda row: row['key'])


def focused_app_window(runtime, pids):
    """Observe a mapped keyboard target in this fixture's compositor, read-only.

    Process creation and a cached /stream frame precede Wayland surface mapping.
    A Close event sent then has no recipient; the compositor tree supplies the
    missing input-readiness condition without sleeping or retrying the action.
    """
    def receive(stream, size):
        result = bytearray()
        while len(result) < size:
            piece = stream.recv(size - len(result))
            if not piece:
                raise RuntimeError('Truncated private compositor tree response')
            result.extend(piece)
        return bytes(result)

    def find(node):
        rect = node.get('rect', {})
        if (node.get('pid') in pids and node.get('focused') is True
                and node.get('visible', True) is not False
                and rect.get('width', 0) > 0 and rect.get('height', 0) > 0):
            return {'pid': node['pid'], 'focused': True,
                    'width': rect['width'], 'height': rect['height']}
        for child in node.get('nodes', []) + node.get('floating_nodes', []):
            result = find(child)
            if result:
                return result
        return None

    for path in runtime.rglob('sway-ipc.*.sock'):
        if not path.is_socket():
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(1)
                client.connect(str(path))
                client.sendall(b'i3-ipc' + struct.pack('=II', 0, 4))  # GET_TREE; no commands.
                header = receive(client, 14)
                size, kind = struct.unpack('=II', header[6:])
                if header[:6] != b'i3-ipc' or kind != 4 or size > 2 * 1024 * 1024:
                    raise RuntimeError('Invalid private compositor tree response')
                return find(json.loads(receive(client, size)))
        except (ConnectionError, FileNotFoundError, TimeoutError):
            continue
    return None


def pinned_hello_offer(url, path):
    with urllib.request.urlopen(url, timeout=12) as response:
        catalogue = response.read(2 * 1024 * 1024 + 1)
    if len(catalogue) > 2 * 1024 * 1024:
        raise RuntimeError('App catalogue exceeds bounded input size')
    offers = [item for item in tomllib.loads(catalogue.decode()).get('app', []) if item.get('path') == path]
    if len(offers) == 1:
        offer = offers[0]
        digest, size = offer.get('sha256'), offer.get('size')
        if (isinstance(digest, str) and len(digest) == 64 and type(size) is int and size > 0
                and not offer.get('runtime') and not offer.get('provides')):
            return offer
    raise RuntimeError('Catalogue does not publish one SHA-256- and size-pinned Hello World bundle')


def hosted_app_pids(uid, work_dir, *, name=None):
    """Find processes owned by this app, including its AppImage launcher."""
    pids = []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if (proc / 'stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                continue
            if proc.stat().st_uid != uid or (proc / 'cwd').resolve() != work_dir:
                continue
            if b'FLIPCTL_HOSTED=1' not in (proc / 'environ').read_bytes().split(b'\0'):
                continue
            if name is None or (proc / 'comm').read_text().strip() == name:
                pids.append(int(proc.name))
        except OSError:
            continue
    return pids


def app_lifecycle_in(panel, uid, home, env):
    """Use the published Hello app; never overwrite an already installed user copy."""
    path = 'hello-aarch64.fap.AppImage'
    key = 'hello-aarch64'
    with step('Verify Hello World is not installed and read its pinned catalogue entry'):
        installed = app_inventory(panel.installed_apps())
        if any(item['key'] == key for item in installed):
            raise RuntimeError('App lifecycle needs Hello World absent from the dedicated test image')
        url = env.get('FLIPCTL_APPS_URL',
                      'https://raw.githubusercontent.com/flipperdevices/flipctl-apps/dev/apps.toml')
        offer = pinned_hello_offer(url, path)
        bundle = home / 'Apps' / path
        data = Path(env.get('XDG_DATA_HOME', str(home / '.local/share'))) / 'flipctl/apps' / key
        cache = Path(env.get('XDG_CACHE_HOME', str(home / '.cache'))) / 'flipctl/bundles' / key
        if any(p.exists() for p in (bundle, data, cache)):
            raise RuntimeError('Hello World has preexisting files or app state; use a clean dedicated fixture')

    def cleanup():
        with step('Stop leftover app processes and confirm the app files are gone'):
            for pid in hosted_app_pids(uid, data):
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            # Give the panel time to forget a terminated app before uninstalling.
            for _ in range(15):
                response = panel.remove_app(key)
                if response.get('ok') or response.get('said') == 'no such app':
                    break
                time.sleep(0.2)
            if any(p.exists() for p in (bundle, data, cache)):
                raise RuntimeError('App lifecycle cleanup did not remove all test-owned files')

    ready_window = None
    pending = None
    try:
        with step('Install Hello World through the app manager and verify its SHA-256 and size'):
            install = panel.install_app(path)
            if install.get('ok') is not True:
                raise RuntimeError('App Manager failed to install Hello World: ' + str(install))
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
            if digest != offer['sha256'] or bundle.stat().st_size != offer['size']:
                raise RuntimeError('Installed app bytes do not match the catalogue SHA-256 and size')
        with step('Launch Hello World and wait for its focused window'):
            launch = panel.run_app(key)
            if launch.get('ok') is not True:
                raise RuntimeError('App Manager rejected Hello World launch')
            deadline = time.monotonic() + 20
            previous_window = None
            while time.monotonic() < deadline:
                pids = hosted_app_pids(uid, data, name='hello-app')
                if pids:
                    ready_window = focused_app_window(Path(env['XDG_RUNTIME_DIR']), pids)
                    if ready_window is not None and ready_window == previous_window:
                        break
                    previous_window = ready_window
                else:
                    previous_window = None
                time.sleep(0.2)
            else:
                raise RuntimeError('Accepted app launch never produced a mapped focused Hello World window')
        with step('Read the panel frame while the app is running'):
            frame = panel.frame()
        with step('Verify the app manager refuses to uninstall the running app'):
            refused = panel.remove_app(key)
            if refused.get('ok') is not False or 'running' not in refused.get('said', ''):
                raise RuntimeError('App Manager did not protect the running app from uninstall')
        with step('Close the app with the Esc soft key through the panel input endpoint'):
            panel.press_key('esc')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and hosted_app_pids(uid, data):
                time.sleep(0.1)
            closed = not hosted_app_pids(uid, data)
            if not closed:
                raise HelloAppCloseTimeout('Close input did not terminate the hosted Hello World app')
        with step('Uninstall Hello World through the app manager'):
            deadline = time.monotonic() + 5
            while True:
                removal = panel.remove_app(key)
                if removal.get('ok') or time.monotonic() >= deadline:
                    break
                time.sleep(0.2)
        return {'install': install, 'sha256': digest, 'launch': launch, 'hosted_pids': pids,
                'frame': frame, 'closed_via_input': closed, 'remove': removal,
                'running_uninstall_refused': refused,
                'input_ready_window': ready_window,
                'files_removed': not any(p.exists() for p in (bundle, data, cache)),
                'inventory_restored': app_inventory(panel.installed_apps()) == installed}
    except Exception as error:
        error.fone_diagnostics = {'owned_hosted_pids': hosted_app_pids(uid, data),
                                  'input_ready_window': ready_window}
        pending = error
        raise
    finally:
        finish_cleanup(pending, cleanup)


def owned_session_processes(session_id, uid, home):
    """Sway/apps create process groups of their own but retain this session."""
    pids = []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
            if fields[0] == 'Z':
                continue
            same_session = int(fields[3]) == session_id
            same_home = (proc.stat().st_uid == uid and
                         ('HOME=' + str(home)).encode() in (proc / 'environ').read_bytes().split(b'\0'))
            if same_session or same_home:
                pids.append(int(proc.name))
        except (OSError, ValueError, IndexError, ProcessLookupError):
            pass
    return pids


def stop_owned_session(process, uid, home):
    for signum, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        deadline = time.monotonic() + seconds
        while True:
            pids = owned_session_processes(process.pid, uid, home)
            if not pids:
                break
            for pid in pids:
                try:
                    os.kill(pid, signum)
                except ProcessLookupError:
                    pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
    process.wait(timeout=5)
    if owned_session_processes(process.pid, uid, home):
        raise RuntimeError('Isolated panel/downloader/app processes did not terminate; preserving private root')


def deny_new_privileges():
    """Set the kernel privilege barrier in the dropped-UID child before exec.

    FlipCTL's startup includes a live-root backup reaper. A private HOME alone
    does not contain that operation: sudo must be unable to grant privileges.
    The flag also follows every downloader, compositor and hosted app child.
    """
    if os.geteuid() == 0:
        raise RuntimeError('The isolated app fixture must run as a non-root service user')
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
                      ctypes.c_ulong, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    if prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), 'Could not deny child privilege escalation')
    if prctl(39, 0, 0, 0, 0) != 1:  # PR_GET_NO_NEW_PRIVS
        raise RuntimeError('Kernel did not retain the child privilege barrier')


def verify_isolated_privileges(process, uid):
    fields = {}
    for line in Path('/proc', str(process.pid), 'status').read_text().splitlines():
        key, separator, value = line.partition(':')
        if separator:
            fields[key] = value.strip()
    if (fields.get('NoNewPrivs') != '1'
            or fields.get('Uid', '').split() != [str(uid)] * 4
            or any(int(fields.get(key, '-1'), 16) != 0 for key in ('CapPrm', 'CapEff', 'CapAmb'))):
        raise RuntimeError('The isolated panel acquired unexpected UID/capabilities or lost no-new-privileges')


def panel_lifecycle_evidence(path):
    """Keep bounded rendering/input milestones without dumping general app logs."""
    try:
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 256 * 1024))
            lines = stream.read(256 * 1024).decode(errors='replace').splitlines()
        return [line[:300] for line in lines
                if line.startswith(('key ', 'remote viewer ', 'wl: first frame'))
                or (line.startswith('app ') and ('exited' in line or 'drew nothing' in line))][-30:]
    except OSError:
        return []


def app_lifecycle():
    """Own the actual binary's whole session, including unbounded HTTP downloads.

    The installed service is observed separately by IPC/frame tests. This real
    headless instance uses a private HOME and XDG state so it can be stopped before
    deleting files, even if its install HTTP connection times out mid-download.
    """
    directory = None
    process = None
    pending = None

    def cleanup():
        with step('Stop the isolated FlipCTL session and delete its private home'):
            if process is not None:
                stop_owned_session(process, uid, directory)
            # No curl handler, compositor or app can rename a .part after this removal.
            shutil.rmtree(directory)

    try:
        with step('Prepare a private home and a free local port for an isolated FlipCTL instance'):
            uid, _, service_env = service_environment()
            if uid == 0:
                raise RuntimeError('The isolated app fixture requires a non-root FlipCTL service user')
            account = pwd.getpwuid(uid)
            directory = Path(tempfile.mkdtemp(prefix='fone-app-manager-qa-', dir='/var/tmp'))
            os.chown(directory, uid, account.pw_gid)
            environment = dict(os.environ, HOME=str(directory), XDG_RUNTIME_DIR=str(directory / 'run'),
                               XDG_DATA_HOME=str(directory / 'data'), XDG_CACHE_HOME=str(directory / 'cache'),
                               XDG_CONFIG_HOME=str(directory / 'config'), XDG_STATE_HOME=str(directory / 'state'),
                               TMPDIR=str(directory / 'tmp'), APPIMAGE_EXTRACT_AND_RUN='1', FLIPCTL_KEYLOG='1')
            for name in ('run', 'data', 'cache', 'config', 'state', 'tmp'):
                (directory / name).mkdir(mode=0o700)
                os.chown(directory / name, uid, account.pw_gid)
            if 'FLIPCTL_APPS_URL' in service_env:
                environment['FLIPCTL_APPS_URL'] = service_env['FLIPCTL_APPS_URL']
            else:
                environment.pop('FLIPCTL_APPS_URL', None)
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
        with (directory / 'panel.log').open('wb') as log:
            with step('Start the installed FlipCTL binary headless as the unprivileged service user'):
                process = subprocess.Popen(['/usr/bin/flipctl', '--headless', '--remote', '127.0.0.1:' + str(port)],
                    env=environment, stdout=log, stderr=log, start_new_session=True,
                    user=uid, group=account.pw_gid, extra_groups=os.getgrouplist(account.pw_name, account.pw_gid),
                    preexec_fn=deny_new_privileges)
                verify_isolated_privileges(process, uid)
            isolated = Panel(port)
            with step('Wait for the isolated app manager API to answer'):
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError('The installed FlipCTL binary could not run the isolated headless app fixture')
                    try:
                        isolated.installed_apps()
                        break
                    except (OSError, http.client.HTTPException):
                        time.sleep(0.2)
                else:
                    raise RuntimeError('The isolated installed FlipCTL did not expose its app manager')
            result = app_lifecycle_in(isolated, uid, directory, environment)
            result['panel_lifecycle'] = panel_lifecycle_evidence(directory / 'panel.log')
    except Exception as error:
        if directory is not None:
            error.fone_diagnostics = {**getattr(error, 'fone_diagnostics', {}),
                                      'panel_lifecycle': panel_lifecycle_evidence(directory / 'panel.log')}
        pending = error
        raise
    finally:
        # A failed stop skips removal, preserving the private root for recovery.
        if directory is not None:
            finish_cleanup(pending, cleanup)
    result['isolated_instance_stopped'] = True
    return result


KODI_UNIT = 'kodi.service'


def kodi_running():
    """Kodi's own binary; the kodi and kodi-standalone wrappers around it do not count."""
    return subprocess.run(['pgrep', '-x', 'kodi.bin'], capture_output=True, timeout=3).returncode == 0


def kodi_unit():
    return subprocess.run(['systemctl', 'is-active', KODI_UNIT],
                          capture_output=True, text=True, timeout=5).stdout.strip()


def kodi_samples(seconds, needed=3):
    """Consecutive one-second samples of a live Kodi under an active unit; an empty list on timeout."""
    deadline = time.monotonic() + seconds
    samples = []
    while time.monotonic() < deadline and len(samples) < needed:
        unit = kodi_unit()
        if unit == 'active' and kodi_running():
            samples.append({'unit': unit, 'kodi_running': True})
        else:
            samples.clear()
        time.sleep(1)
    return samples if len(samples) == needed else []


def mediabox():
    """Kodi as the TV Media Box profile ships it: a boot-time service on the main display.

    A started unit is not playback and not even a window, so the process is watched
    on its own, and the service is left running as it was found.
    """
    with step('Verify the booted profile is TV Media Box and its main display is connected'):
        origin = next((line.partition('=')[2] for line in Path('/etc/profile_origin').read_text().splitlines()
                       if line.startswith('origin_stock_name=')), '')
        if not origin.startswith('@TV-Media-Box_'):
            raise RuntimeError('MediaBox scenario must run in the TV Media Box profile, not in ' + (origin or 'an unknown one'))
        # The same connectors the profile's kodi-display-gate waits for before it starts Kodi.
        displays = sorted(path.parent.name for pattern in ('card*-HDMI-A-1/status', 'card*-DP-1/status')
                          for path in Path('/sys/class/drm').glob(pattern)
                          if path.read_text().strip() == 'connected')
        if not displays:
            raise RuntimeError('MediaBox scenario requires a connected HDMI or DP display')
    with step('Observe Kodi running under ' + KODI_UNIT + ' in three consecutive samples'):
        started = kodi_samples(60)
        if not started:
            raise RuntimeError('Kodi did not stay alive after the TV Media Box profile booted: '
                               + KODI_UNIT + ' is ' + (kodi_unit() or 'unknown'))
    stopped = restarted = None
    pending = None

    def cleanup():
        nonlocal restarted
        with step('Start ' + KODI_UNIT + ' again and observe Kodi running'):
            subprocess.run(['systemctl', 'start', '--no-block', KODI_UNIT], capture_output=True, timeout=10)
            restarted = kodi_samples(45)
            if not restarted:
                raise RuntimeError('Kodi did not come back after ' + KODI_UNIT + ' was started again')

    try:
        with step('Stop ' + KODI_UNIT + ' and wait for Kodi to exit'):
            # The unit's own stop asks Kodi to quit and gives it five seconds before killing it.
            subprocess.run(['systemctl', 'stop', KODI_UNIT], capture_output=True, timeout=30)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                stopped = {'unit': kodi_unit(), 'kodi_running': kodi_running()}
                if stopped['unit'] in ('inactive', 'failed') and not stopped['kodi_running']:
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError('Stopping ' + KODI_UNIT + ' left Kodi running')
    except Exception as error:
        pending = error
        raise
    finally:
        finish_cleanup(pending, cleanup)
    return {'profile_origin': origin, 'displays': displays, 'alive_samples': started,
            'stopped': stopped, 'restarted_samples': restarted}


def main():
    JOURNAL.clear()
    stopping = []

    def terminate(signum, frame):
        # Only the first SIGTERM interrupts: a second one must not abort the cleanup the first started.
        if not stopping:
            stopping.append(signum)
            raise RuntimeError('Application scenario interrupted; cleaning its owned resources')

    # Caught, never ignored: an ignored SIGTERM would survive exec into the cleanup's children.
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        request = json.load(sys.stdin)
        panel = Panel(request.get('port', 8899))
        actions = {'ipc': ipc_ping, 'frame': lambda: remote_frame(panel), 'apps-remove': lambda: app_remove(panel),
                   'apps-lifecycle': app_lifecycle,
                   'apps-unknown': lambda: app_unknown(panel), 'mediabox': mediabox}
        try:
            try:
                result = {'ok': True, 'observation': actions[request['action']]()}
            finally:
                # The scenario is over: no later signal may replace its reply.
                stopping.append('done')
        except Exception as error:
            result = {'ok': False, 'error': str(error)}
            if isinstance(error, HelloAppCloseTimeout):
                result['error_code'] = 'hello_app_close_timeout'
            if getattr(error, 'fone_diagnostics', None):
                result['diagnostics'] = error.fone_diagnostics
        result['steps'] = JOURNAL
        print(json.dumps(result))
        return 0 if result['ok'] else 1
    finally:
        # In-process callers keep their own handler.
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
