#!/usr/bin/env python3
"""Install, launch, close and uninstall the Hello app in an isolated FlipCTL instance (stdlib only)."""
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
import tomllib
import urllib.request

import _panel


class HelloAppCloseTimeout(RuntimeError):
    """The hosted app processes stayed alive after Close."""

    # serve() reports this code, unless the cleanup failed too.
    error_code = 'hello_app_close_timeout'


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
    with _panel.step('Verify Hello World is not installed and read its pinned catalogue entry'):
        installed = _panel.app_inventory(panel.installed_apps())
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
        with _panel.step('Stop leftover app processes and confirm the app files are gone'):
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
        with _panel.step('Install Hello World through the app manager and verify its SHA-256 and size'):
            install = panel.install_app(path)
            if install.get('ok') is not True:
                raise RuntimeError('App Manager failed to install Hello World: ' + str(install))
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
            if digest != offer['sha256'] or bundle.stat().st_size != offer['size']:
                raise RuntimeError('Installed app bytes do not match the catalogue SHA-256 and size')
        with _panel.step('Launch Hello World and wait for its focused window'):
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
        with _panel.step('Read the panel frame while the app is running'):
            frame = panel.frame()
        with _panel.step('Verify the app manager refuses to uninstall the running app'):
            refused = panel.remove_app(key)
            if refused.get('ok') is not False or 'running' not in refused.get('said', ''):
                raise RuntimeError('App Manager did not protect the running app from uninstall')
        with _panel.step('Close the app with the Esc soft key through the panel input endpoint'):
            panel.press_key('esc')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and hosted_app_pids(uid, data):
                time.sleep(0.1)
            closed = not hosted_app_pids(uid, data)
            if not closed:
                raise HelloAppCloseTimeout('Close input did not terminate the hosted Hello World app')
        with _panel.step('Uninstall Hello World through the app manager'):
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
                'inventory_restored': _panel.app_inventory(panel.installed_apps()) == installed}
    except Exception as error:
        error.fone_diagnostics = {'owned_hosted_pids': hosted_app_pids(uid, data),
                                  'input_ready_window': ready_window}
        pending = error
        raise
    finally:
        _panel.finish_cleanup(pending, cleanup)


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
        with _panel.step('Stop the isolated FlipCTL session and delete its private home'):
            if process is not None:
                stop_owned_session(process, uid, directory)
            # No curl handler, compositor or app can rename a .part after this removal.
            shutil.rmtree(directory)

    try:
        with _panel.step('Prepare a private home and a free local port for an isolated FlipCTL instance'):
            uid, _, service_env = _panel.service_environment()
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
            with _panel.step('Start the installed FlipCTL binary headless as the unprivileged service user'):
                process = subprocess.Popen(['/usr/bin/flipctl', '--headless', '--remote', '127.0.0.1:' + str(port)],
                    env=environment, stdout=log, stderr=log, start_new_session=True,
                    user=uid, group=account.pw_gid, extra_groups=os.getgrouplist(account.pw_name, account.pw_gid),
                    preexec_fn=deny_new_privileges)
                verify_isolated_privileges(process, uid)
            isolated = _panel.Panel(port)
            with _panel.step('Wait for the isolated app manager API to answer'):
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
            _panel.finish_cleanup(pending, cleanup)
    result['isolated_instance_stopped'] = True
    return result


def scenario(request):
    return app_lifecycle()


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ()))
