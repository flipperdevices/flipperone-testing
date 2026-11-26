"""Failure-oriented protocol and cleanup checks for shipped product scenarios."""
import ast
import io
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tests.framework.fakes.frozen.signal_tools import MARKER, START_TIMEOUT, alive
from tests.framework.fakes.scenario_loader import load

_panel = load('_panel')
flipctl_ipc = load('flipctl_ipc')
flipctl_frame = load('flipctl_frame')
apps_remove = load('apps_remove')
apps_unknown = load('apps_unknown')
apps_lifecycle = load('apps_lifecycle')
mediabox_service = load('mediabox_service')
_profile_volume = load('_profile_volume')
linux_update = load('linux_update')
profile_tools_lifecycle = load('profile_tools_lifecycle')


class FrameResponse(io.BytesIO):
    status = 200


class Connection:
    def __init__(self, response):
        self.response = response
        self.closed = False

    def request(self, *args):
        pass

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def test_real_frame_protocol_ignores_heartbeat_but_requires_complete_panel(monkeypatch):
    pixels = bytes(range(256)) * 144
    connection = Connection(FrameResponse(b'\0' * 8 + struct.pack('<4H', 0, 0, 256, 144) + pixels))
    monkeypatch.setattr(_panel.http.client, 'HTTPConnection', lambda *args, **kwargs: connection)
    observed = _panel.Panel().frame()
    assert observed['bytes'] == 36864 and observed['distinct_greys'] == 256
    assert connection.closed


@pytest.mark.parametrize('payload,reason', [
    (struct.pack('<4H', 0, 0, 256, 144) + b'x', 'Truncated panel pixels'),
    (b'123', 'Truncated panel frame header'),
    (struct.pack('<4H', 0, 0, 65535, 65535), 'Unexpected panel frame region'),
])
def test_corrupt_or_oversized_stream_cannot_pass_as_a_rendered_frame(monkeypatch, payload, reason):
    connection = Connection(FrameResponse(payload))
    monkeypatch.setattr(_panel.http.client, 'HTTPConnection', lambda *args, **kwargs: connection)
    with pytest.raises(RuntimeError, match=reason):
        _panel.Panel().frame()
    assert connection.closed


def test_app_fixture_removed_when_discovery_api_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(_panel, 'service_environment', lambda: (os.getuid(), tmp_path, {}))
    neighbor = tmp_path / 'Apps' / 'unrelated.py'
    neighbor.parent.mkdir()
    neighbor.write_text('keep me')
    class BrokenPanel(_panel.Panel):
        def request(self, *args):
            raise RuntimeError('discovery unavailable')
    with pytest.raises(RuntimeError, match='discovery unavailable'):
        apps_remove.app_remove(BrokenPanel())
    assert list(neighbor.parent.iterdir()) == [neighbor]
    assert not list(tmp_path.glob('.local/share/flipctl/apps/qa-*'))
    assert not list(tmp_path.glob('.cache/flipctl/bundles/qa-*'))
    assert not (tmp_path / '.local').exists() and not (tmp_path / '.cache').exists()
    assert neighbor.read_text() == 'keep me'


def test_unknown_app_failures_do_not_require_a_previous_install_case():
    class Panel(_panel.Panel):
        def request(self, path, body=None):
            if path == '/apps.json':
                return {'installed': [{'key': 'existing'}]}
            assert body['key'].startswith('qa-missing-')
            return {'ok': False, 'said': 'no such app'}
    result = apps_unknown.app_unknown(Panel())
    assert result['inventory_unchanged']
    assert set(result['answers']) == {'run', 'remove'}


@pytest.mark.parametrize('down_fails', [False, True])
def test_panel_sends_one_key_down_and_up_without_waiting(monkeypatch, down_fails):
    panel = _panel.Panel()
    events = []

    def request(path, body, *, json_response):
        assert path == '/input' and json_response is False
        events.append(body)
        if down_fails and body['down']:
            raise RuntimeError('key down response lost')

    def unexpected_sleep(seconds):
        pytest.fail(f'Key tap waited {seconds} seconds before release')

    monkeypatch.setattr(panel, 'request', request)
    monkeypatch.setattr(_panel.time, 'sleep', unexpected_sleep)
    if down_fails:
        with pytest.raises(RuntimeError, match='key down response lost'):
            panel.press_key('esc')
    else:
        panel.press_key('esc')
    assert events == [{'key': 'esc', 'down': True}, {'key': 'esc', 'down': False}]


def test_profile_boot_oracle_requires_real_kernel_and_initrd(tmp_path):
    entry = tmp_path / 'boot/loader/entries/qa.conf'
    entry.parent.mkdir(parents=True)
    kernel = tmp_path / '@QA/usr/lib/modules/test/vmlinuz'
    kernel.parent.mkdir(parents=True)
    kernel.write_bytes(b'real-kernel-fixture')
    initrd = kernel.parent / 'initrd'
    initrd.write_bytes(b'real-initrd-fixture')
    entry.write_text('linux /@QA/usr/lib/modules/test/vmlinuz\n'
                     'initrd /@QA/usr/lib/modules/test/initrd\noptions rootflags=subvol=@QA,compress=zstd\n')
    assert _profile_volume.entries(tmp_path, '@QA') == ['qa.conf']
    initrd.unlink()
    with pytest.raises(RuntimeError, match='missing/empty/outside initrd'):
        _profile_volume.entries(tmp_path, '@QA')


@pytest.mark.parametrize('unmount_fails,lost_allocation_reply', [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize('image_gib,free_gib', [(8, 4), (16, 20)])
def test_failed_profile_setup_detaches_owned_loop_and_never_deletes_failed_mount(
        monkeypatch, tmp_path, unmount_fails, lost_allocation_reply, image_gib, free_gib):
    root = tmp_path / 'scratch'
    root.mkdir()
    monkeypatch.setattr(_profile_volume.tempfile, 'mkdtemp', lambda **kwargs: str(root))
    monkeypatch.setattr(_profile_volume, 'origin', lambda path: '@Minimal_100_stock')
    monkeypatch.setattr(_profile_volume, 'info', lambda path: {'Flags': 'readonly'})
    monkeypatch.setattr(_profile_volume, 'mounted', lambda path: False)
    monkeypatch.setattr(_profile_volume.shutil, 'which', lambda tool: '/bin/' + tool)
    monkeypatch.setattr(_profile_volume.shutil, 'disk_usage', lambda path: SimpleNamespace(free=(free_gib + 1) * 1024**3))
    calls = []
    def run(*argv, **kwargs):
        calls.append(argv)
        if argv[:4] == ('findmnt', '-n', '-o', 'FSTYPE'):
            return 'btrfs'
        if argv[:4] == ('findmnt', '-n', '-o', 'UUID'):
            return '12345678-1234-1234-1234-123456789012'
        if argv[0] == 'losetup' and '--find' in argv:
            assert (root / 'target.btrfs').stat().st_size == image_gib * 1024**3
            if lost_allocation_reply:
                raise subprocess.TimeoutExpired('losetup allocation reply lost', 120)
            return '/dev/loop42'
        if argv[:4] == ('losetup', '--noheadings', '--output', 'BACK-FILE'):
            return str(root / 'target.btrfs')
        if argv[:3] == ('losetup', '--json', '--list'):
            if lost_allocation_reply:
                import json
                return json.dumps({'loopdevices': [{'name': '/dev/loop42', 'back-file': str(root / 'target.btrfs')}]})
            return '{"loopdevices":[]}'
        if argv[:3] == ('btrfs', 'subvolume', 'create'):
            raise RuntimeError('seed setup failed')
        if argv == ('umount', str(root / 'target')) and unmount_fails:
            raise RuntimeError('target still busy')
        return ''
    monkeypatch.setattr(_profile_volume, 'run', run)
    expected = subprocess.TimeoutExpired if lost_allocation_reply else RuntimeError
    with pytest.raises(expected):
        with _profile_volume.volume(image_gib=image_gib, free_gib=free_gib):
            pytest.fail('Failed setup must not yield a filesystem')
    assert ('losetup', '--detach', '/dev/loop42') in calls
    assert ('umount', str(root / 'source')) in calls
    assert root.exists() is unmount_fails


@pytest.mark.parametrize('image_gib,free_gib', [(8, 4), (16, 20)])
def test_profile_scratch_admission_reports_required_physical_space_before_loop_allocation(
        monkeypatch, tmp_path, image_gib, free_gib):
    root = tmp_path / 'scratch'
    root.mkdir()
    monkeypatch.setattr(_profile_volume.tempfile, 'mkdtemp', lambda **kwargs: str(root))
    monkeypatch.setattr(_profile_volume, 'origin', lambda path: '@Desktop_100_stock')
    monkeypatch.setattr(_profile_volume, 'info', lambda path: {'Flags': 'readonly'})
    monkeypatch.setattr(_profile_volume, 'mounted', lambda path: False)
    monkeypatch.setattr(_profile_volume.shutil, 'which', lambda tool: '/bin/' + tool)
    monkeypatch.setattr(_profile_volume.shutil, 'disk_usage', lambda path: SimpleNamespace(free=free_gib * 1024**3 - 1))
    calls = []
    def run(*argv, **kwargs):
        calls.append(argv)
        if argv[:4] == ('findmnt', '-n', '-o', 'FSTYPE'):
            return 'btrfs'
        if argv[:4] == ('findmnt', '-n', '-o', 'UUID'):
            return '12345678-1234-1234-1234-123456789012'
        assert argv[0] in ('mount', 'umount'), 'Insufficient storage must not allocate/query a loop image'
        return ''
    monkeypatch.setattr(_profile_volume, 'run', run)
    with pytest.raises(RuntimeError, match=f'at least {free_gib} GiB free scratch storage'):
        with _profile_volume.volume(image_gib=image_gib, free_gib=free_gib):
            pytest.fail('Insufficient physical storage must fail before yielding a filesystem')
    assert ('umount', str(root / 'source')) in calls
    assert not root.exists()


def test_update_requires_a_pinned_numeric_build_before_allocating_storage(monkeypatch):
    monkeypatch.setattr(_profile_volume, 'volume', lambda: pytest.fail('must validate input first'))
    with pytest.raises(RuntimeError, match='numeric real target'):
        linux_update.linux_update('latest')


def test_isolated_panel_ownership_includes_other_process_groups_and_detached_home(monkeypatch, tmp_path):
    procroot = tmp_path / 'proc'
    procroot.mkdir()
    private = tmp_path / 'owned-home'
    for pid, group, session, home in ((50, 50, 50, '/service'), (51, 51, 50, '/service'),
                                      (52, 52, 52, str(private)), (53, 53, 53, '/service')):
        proc = procroot / str(pid)
        proc.mkdir()
        (proc / 'stat').write_text(f'{pid} (fixture) S 1 {group} {session} 0 0')
        (proc / 'environ').write_bytes(('HOME=' + home).encode() + b'\0')
    real_path = apps_lifecycle.Path
    monkeypatch.setattr(apps_lifecycle, 'Path', lambda *args: procroot if args == ('/proc',) else real_path(*args))
    assert sorted(apps_lifecycle.owned_session_processes(50, os.getuid(), private)) == [50, 51, 52]


def test_cleanup_failure_is_the_verdict_only_without_a_scenario_failure():
    def cleanup():
        raise RuntimeError('cleanup left files')
    with pytest.raises(RuntimeError, match='cleanup left files'):
        _panel.finish_cleanup(None, cleanup)
    pending = RuntimeError('scenario failed')
    pending.fone_diagnostics = {'owned_hosted_pids': [7]}
    _panel.finish_cleanup(pending, cleanup)
    assert pending.fone_diagnostics == {'owned_hosted_pids': [7],
                                        'cleanup_error': 'RuntimeError: cleanup left files'}


class Kodi:
    """A TV Media Box root: /etc/profile_origin, a DRM connector and a kodi.service that obeys systemctl."""

    def __init__(self, monkeypatch, tmp_path, origin='@TV-Media-Box_1354_stock', display='connected'):
        self.running, self.stops, self.starts, self.calls = True, True, True, []
        (tmp_path / 'profile_origin').write_text('origin_stock_name=' + origin + '\n')
        status = tmp_path / 'drm/card2-HDMI-A-1/status'
        status.parent.mkdir(parents=True)
        status.write_text(display + '\n')
        real_path = mediabox_service.Path
        places = {'/etc/profile_origin': tmp_path / 'profile_origin', '/sys/class/drm': tmp_path / 'drm'}
        monkeypatch.setattr(mediabox_service, 'Path',
                            lambda value, *rest: real_path(places.get(str(value), value), *rest))
        clock = iter(range(0, 100000))
        monkeypatch.setattr(mediabox_service.time, 'monotonic', lambda: next(clock))
        monkeypatch.setattr(mediabox_service.time, 'sleep', lambda seconds: None)
        monkeypatch.setattr(mediabox_service.subprocess, 'run', self.run)

    def run(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == 'pgrep':
            return SimpleNamespace(returncode=0 if self.running else 1)
        if argv[1] == 'is-active':
            return SimpleNamespace(stdout=('active' if self.running else 'inactive') + '\n')
        if argv[1] == 'stop' and self.stops:
            self.running = False
        if argv[1] == 'start' and self.starts:
            self.running = True
        return SimpleNamespace(returncode=0, stdout='')


def test_mediabox_watches_kodi_then_stops_and_restarts_its_service(monkeypatch, tmp_path):
    kodi = Kodi(monkeypatch, tmp_path)
    result = mediabox_service.mediabox()
    assert result['profile_origin'] == '@TV-Media-Box_1354_stock' and result['displays'] == ['card2-HDMI-A-1']
    assert result['alive_samples'] == result['restarted_samples'] == [{'unit': 'active', 'kodi_running': True}] * 3
    assert result['stopped'] == {'unit': 'inactive', 'kodi_running': False}
    changes = [argv[1:] for argv in kodi.calls if argv[0] == 'systemctl' and argv[1] in ('stop', 'start')]
    assert changes == [['stop', 'kodi.service'], ['start', '--no-block', 'kodi.service']]


@pytest.mark.parametrize('settings,reason', [
    ({'origin': '@Desktop_1354_stock'}, 'must run in the TV Media Box profile, not in @Desktop_1354_stock'),
    ({'display': 'disconnected'}, 'requires a connected HDMI or DP display'),
])
def test_mediabox_refuses_another_profile_or_a_missing_display_without_touching_the_service(
        monkeypatch, tmp_path, settings, reason):
    kodi = Kodi(monkeypatch, tmp_path, **settings)
    with pytest.raises(RuntimeError, match=reason):
        mediabox_service.mediabox()
    assert not kodi.calls


def test_mediabox_that_never_starts_kodi_fails_without_stopping_anything(monkeypatch, tmp_path):
    kodi = Kodi(monkeypatch, tmp_path)
    kodi.running = False
    with pytest.raises(RuntimeError, match='did not stay alive after the TV Media Box profile booted'):
        mediabox_service.mediabox()
    assert not [argv for argv in kodi.calls if argv[1] in ('stop', 'start')]


def test_mediabox_stop_that_leaves_kodi_running_is_a_failure_and_still_restarts_the_service(monkeypatch, tmp_path):
    kodi = Kodi(monkeypatch, tmp_path)
    kodi.stops = False
    with pytest.raises(RuntimeError, match='left Kodi running'):
        mediabox_service.mediabox()
    assert ['systemctl', 'start', '--no-block', 'kodi.service'] in kodi.calls


def test_mediabox_whose_service_does_not_come_back_is_a_failure(monkeypatch, tmp_path):
    kodi = Kodi(monkeypatch, tmp_path)
    kodi.starts = False
    with pytest.raises(RuntimeError, match='did not come back'):
        mediabox_service.mediabox()


def test_hello_catalogue_without_pinned_size_is_rejected_before_install(monkeypatch, tmp_path):
    catalogue = b'[[app]]\npath = "hello-aarch64.fap.AppImage"\nsha256 = "' + b'a' * 64 + b'"\n'
    class Response(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(apps_lifecycle.urllib.request, 'urlopen', lambda url, timeout: Response(catalogue))
    calls = []
    def request(path, body=None):
        calls.append(path)
        return {'installed': []}
    panel = _panel.Panel()
    monkeypatch.setattr(panel, 'request', request)
    with pytest.raises(RuntimeError, match='size-pinned'):
        apps_lifecycle.app_lifecycle_in(panel, os.getuid(), tmp_path, {})
    assert calls == ['/apps.json']


def isolated_panel(monkeypatch, tmp_path):
    directory = tmp_path / 'app-private'
    directory.mkdir()
    monkeypatch.setattr(apps_lifecycle.tempfile, 'mkdtemp', lambda **kwargs: str(directory))
    uid = os.getuid() or 1000
    monkeypatch.setattr(_panel, 'service_environment', lambda: (uid, tmp_path, {}))
    monkeypatch.setattr(apps_lifecycle.pwd, 'getpwuid',
                        lambda selected: SimpleNamespace(pw_gid=os.getgid(), pw_name='fixture'))
    monkeypatch.setattr(apps_lifecycle.os, 'getgrouplist', lambda *args: [os.getgid()])
    monkeypatch.setattr(apps_lifecycle.os, 'chown', lambda *args: None)
    class Reservation:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def bind(self, *args):
            pass
        def getsockname(self):
            return ('127.0.0.1', 45678)
    monkeypatch.setattr(apps_lifecycle.socket, 'socket', Reservation)
    process = SimpleNamespace(pid=55, poll=lambda: None)
    def start(*args, **kwargs):
        assert kwargs['user'] == uid and uid != 0
        assert kwargs['preexec_fn'] is apps_lifecycle.deny_new_privileges
        assert kwargs['env']['APPIMAGE_EXTRACT_AND_RUN'] == '1'
        assert kwargs['env']['TMPDIR'] == str(directory / 'tmp')
        return process
    monkeypatch.setattr(apps_lifecycle.subprocess, 'Popen', start)
    monkeypatch.setattr(apps_lifecycle, 'verify_isolated_privileges', lambda *args: None)
    monkeypatch.setattr(_panel, 'Panel', lambda port: SimpleNamespace(installed_apps=lambda: []))
    return directory, process


def test_failed_panel_setup_removes_the_partially_prepared_home(monkeypatch, tmp_path):
    directory, _ = isolated_panel(monkeypatch, tmp_path)

    def chown(path, *args):
        if path == directory / 'run':
            raise PermissionError('cannot prepare the runtime directory')

    monkeypatch.setattr(apps_lifecycle.os, 'chown', chown)
    with pytest.raises(PermissionError, match='cannot prepare the runtime directory'):
        apps_lifecycle.app_lifecycle()
    assert not directory.exists()


def test_failed_panel_stop_keeps_the_scenario_error_and_private_root(monkeypatch, tmp_path):
    directory, _ = isolated_panel(monkeypatch, tmp_path)
    def timeout(*args):
        raise subprocess.TimeoutExpired('install HTTP', 90)
    monkeypatch.setattr(apps_lifecycle, 'app_lifecycle_in', timeout)
    def stop(*args):
        raise RuntimeError('Isolated panel/downloader/app processes did not terminate; preserving private root')
    monkeypatch.setattr(apps_lifecycle, 'stop_owned_session', stop)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        apps_lifecycle.app_lifecycle()
    assert 'did not terminate' in raised.value.fone_diagnostics['cleanup_error']
    assert directory.exists()


def test_timed_out_install_stops_panel_session_before_removing_partial_download(monkeypatch, tmp_path):
    directory, process = isolated_panel(monkeypatch, tmp_path)
    stopped = []
    def timeout(*args):
        (directory / 'hello-aarch64.fap.part').write_bytes(b'in-progress download')
        raise subprocess.TimeoutExpired('install HTTP', 90)
    monkeypatch.setattr(apps_lifecycle, 'app_lifecycle_in', timeout)
    def stop(selected, uid, home):
        assert selected is process and home == directory
        assert (directory / 'hello-aarch64.fap.part').exists()
        stopped.append(True)
    monkeypatch.setattr(apps_lifecycle, 'stop_owned_session', stop)
    original = apps_lifecycle.shutil.rmtree
    def remove(path, *args, **kwargs):
        assert stopped, 'Removing partial files before downloader termination permits a late rename'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(apps_lifecycle.shutil, 'rmtree', remove)
    with pytest.raises(subprocess.TimeoutExpired):
        apps_lifecycle.app_lifecycle()
    assert stopped and not directory.exists()


@pytest.mark.parametrize('target', ['../usr/lib/os-release', '/usr/lib/os-release'])
def test_profile_build_reads_target_root_even_with_absolute_os_release_symlink(tmp_path, target):
    (tmp_path / 'etc').mkdir()
    (tmp_path / 'usr/lib').mkdir(parents=True)
    (tmp_path / 'usr/lib/os-release').write_text('NAME=Flipper\nBUILD_ID="1234"\n')
    (tmp_path / 'etc/os-release').symlink_to(target)
    assert _profile_volume.profile_build(tmp_path) == '1234'


def test_isolated_panel_denies_privilege_gain_before_executing_product_code(monkeypatch):
    calls = []
    class Prctl:
        def __call__(self, *args):
            calls.append(args)
            return 1 if args[0] == 39 else 0
    monkeypatch.setattr(apps_lifecycle.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(apps_lifecycle.ctypes, 'CDLL', lambda *args, **kwargs: SimpleNamespace(prctl=Prctl()))
    apps_lifecycle.deny_new_privileges()
    assert calls == [(38, 1, 0, 0, 0), (39, 0, 0, 0, 0)]


def test_isolated_panel_refuses_root_and_cannot_continue_when_barrier_fails(monkeypatch):
    monkeypatch.setattr(apps_lifecycle.os, 'geteuid', lambda: 0)
    with pytest.raises(RuntimeError, match='non-root'):
        apps_lifecycle.deny_new_privileges()
    monkeypatch.setattr(apps_lifecycle.os, 'geteuid', lambda: 1000)
    class FailedPrctl:
        def __call__(self, *args):
            return -1
    monkeypatch.setattr(apps_lifecycle.ctypes, 'CDLL', lambda *args, **kwargs: SimpleNamespace(prctl=FailedPrctl()))
    with pytest.raises(OSError, match='deny child privilege'):
        apps_lifecycle.deny_new_privileges()


@pytest.mark.parametrize('change', [{}, {'NoNewPrivs': '0'}, {'Uid': '1000 0 0 0'},
                                  {'CapPrm': '1'}, {'CapEff': '1'}, {'CapAmb': '1'}])
def test_executed_panel_must_retain_non_root_identity_and_no_capabilities(monkeypatch, tmp_path, change):
    fields = {'NoNewPrivs': '1', 'Uid': '1000 1000 1000 1000',
              'CapPrm': '00000000', 'CapEff': '00000000', 'CapAmb': '00000000'}
    fields.update(change)
    status = tmp_path / 'status'
    status.write_text('\n'.join(key + ': ' + value for key, value in fields.items()))
    monkeypatch.setattr(apps_lifecycle, 'Path', lambda *args: status)
    if change:
        with pytest.raises(RuntimeError, match='unexpected UID/capabilities'):
            apps_lifecycle.verify_isolated_privileges(SimpleNamespace(pid=50), 1000)
    else:
        apps_lifecycle.verify_isolated_privileges(SimpleNamespace(pid=50), 1000)


@pytest.mark.parametrize('node,ready', [
    ({'pid': 42, 'focused': True, 'rect': {'width': 256, 'height': 144}}, True),
    ({'pid': 42, 'focused': False, 'rect': {'width': 256, 'height': 144}}, False),
    ({'pid': 42, 'focused': True, 'rect': {'width': 0, 'height': 0}}, False),
    ({'pid': 99, 'focused': True, 'rect': {'width': 256, 'height': 144}}, False),
    ({'pid': 42, 'focused': True, 'visible': False, 'rect': {'width': 256, 'height': 144}}, False),
    ({'pid': 42, 'focused': True}, False),
])
def test_process_birth_does_not_establish_app_keyboard_readiness(monkeypatch, node, ready):
    import json
    payload = json.dumps({'nodes': [], 'floating_nodes': [node]}).encode()
    response = io.BytesIO(b'i3-ipc' + struct.pack('=II', len(payload), 4) + payload)
    class PrivateSocket:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def settimeout(self, seconds):
            assert seconds == 1
        def connect(self, path):
            assert path == '/private-owned/sway-ipc.1000.55.sock'
        def sendall(self, data):
            assert data == b'i3-ipc' + struct.pack('=II', 0, 4), 'Readiness must not send compositor commands'
        def recv(self, size):
            return response.read(min(size, 3))  # Native socket reads can be partial.
    class SocketPath:
        def is_socket(self):
            return True
        def __str__(self):
            return '/private-owned/sway-ipc.1000.55.sock'
    runtime = SimpleNamespace(rglob=lambda pattern: [SocketPath()])
    monkeypatch.setattr(apps_lifecycle.socket, 'socket', lambda *args: PrivateSocket())
    observed = apps_lifecycle.focused_app_window(runtime, [42])
    assert bool(observed) is ready
    if ready:
        assert observed == {'pid': 42, 'focused': True, 'width': 256, 'height': 144}


def test_panel_failure_evidence_preserves_only_bounded_input_and_render_milestones(tmp_path):
    log = tmp_path / 'panel.log'
    log.write_text('general output with unrelated contents\n'
                   'key            Escape down=true to Hello World\n'
                   'remote viewer  connected, sending the current app frame\n'
                   'wl: first frame has 45000 lit bytes, 0 blank held back\n'
                   'app            Hello World exited, giving the panel back\n')
    observed = apps_lifecycle.panel_lifecycle_evidence(log)
    assert len(observed) == 4
    assert not any('unrelated' in line for line in observed)


PRODUCT_FILES = [flipctl_ipc, flipctl_frame, apps_remove, apps_unknown, apps_lifecycle, mediabox_service]


def run_as_file(module, argv, stdin):
    """The file's own ``__main__`` block, run in its loaded module: its serve call and request keys; the exit code."""
    tree = ast.parse(Path(module.__file__).read_text(encoding='utf-8'))
    block, = [node for node in tree.body
              if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"]
    code = compile(ast.Module(block.body, type_ignores=[]), module.__file__, 'exec')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.sys, 'argv', [module.__file__, *argv])
        patch.setattr(_panel.sys, 'stdin', io.StringIO(stdin))
        with pytest.raises(SystemExit) as exit:
            exec(code, vars(module))
    return exit.value.code


@pytest.mark.parametrize('argv, stdin', [
    ([], '{}'), (['ipc'], '{}'), (['run', 'x'], '{}'),
    (['run'], json.dumps({'action': 'ipc'})), (['run'], '[]'), (['run'], ''),
], ids=['no argument', 'an action word', 'an extra word', 'the action key', 'a list', 'empty stdin'])
@pytest.mark.parametrize('module', PRODUCT_FILES, ids=lambda module: module.__name__)
def test_a_wrong_start_is_refused_before_the_scenario_runs(monkeypatch, capsys, module, argv, stdin):
    calls = []
    monkeypatch.setattr(module, 'scenario', lambda request: calls.append(request) or {'ran': True})
    assert run_as_file(module, argv, stdin) == 2
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'failed' and reply['error_code'] == 'refused' and reply['error'], reply
    assert (reply['value'], reply['diagnostics'], reply['steps']) == (None, {}, [])
    assert calls == []
    # The same file with its accepted start runs the (spied) scenario once.
    assert run_as_file(module, ['run'], '{}') == 0
    assert json.loads(capsys.readouterr().out)['value'] == {'ran': True} and calls == [{}]


PROFILE_FILES = [profile_tools_lifecycle, linux_update]


@pytest.mark.parametrize('argv, stdin', [
    ([], '{}'), (['profile-lifecycle'], '{}'), (['run', 'x'], '{}'),
    (['run'], json.dumps({'action': 'linux-update'})), (['run'], json.dumps({'build': '200', 'extra': 1})),
    (['run'], '[]'), (['run'], ''),
], ids=['no argument', 'an action word', 'an extra word', 'the action key', 'an unknown key beside build',
        'a list', 'empty stdin'])
@pytest.mark.parametrize('module', PROFILE_FILES, ids=lambda module: module.__name__)
def test_a_wrong_profile_start_is_refused_before_the_scenario_runs(monkeypatch, capsys, module, argv, stdin):
    # The same contract as the product files, through _profile_volume.serve and each file's own request keys.
    calls = []
    monkeypatch.setattr(module, 'scenario', lambda request: calls.append(request) or {'ran': True})
    assert run_as_file(module, argv, stdin) == 2
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'failed' and reply['error_code'] == 'refused' and reply['error'], reply
    assert (reply['value'], reply['diagnostics'], reply['steps']) == (None, {}, [])
    assert calls == []
    assert run_as_file(module, ['run'], '{}') == 0
    assert json.loads(capsys.readouterr().out)['value'] == {'ran': True} and calls == [{}]


@pytest.mark.parametrize('sent, arguments', [
    ({'build': '200', 'source_build': '150'}, ('200', '150')),
    ({'build': '200'}, ('200', None)),
    # Validation is the body's: a value that is no build string still reaches it as it came.
    ({'build': 200, 'source_build': ['150']}, (200, ['150'])),
    ({}, (None, None)),
], ids=['both builds', 'target only', 'unvalidated values', 'empty request'])
def test_linux_update_passes_its_builds_to_the_body_unchanged(monkeypatch, capsys, sent, arguments):
    calls = []
    monkeypatch.setattr(linux_update, 'linux_update', lambda *args: calls.append(args) or {'updated': True})
    assert run_as_file(linux_update, ['run'], json.dumps(sent)) == 0
    assert json.loads(capsys.readouterr().out)['value'] == {'updated': True}
    assert calls == [arguments]


@pytest.mark.parametrize('cleanup_fails', [False, True], ids=['cleanup passed', 'cleanup failed'])
def test_a_close_timeout_carries_its_code_only_when_the_cleanup_passed(monkeypatch, capsys, cleanup_fails):
    def cleanup():
        if cleanup_fails:
            raise RuntimeError('cleanup failed')

    def scenario():
        failure = apps_lifecycle.HelloAppCloseTimeout('Close input did not terminate the hosted Hello World app')
        _panel.finish_cleanup(failure, cleanup)
        raise failure

    monkeypatch.setattr(apps_lifecycle, 'app_lifecycle', scenario)
    monkeypatch.setattr(_panel.sys, 'stdin', io.StringIO('{}'))
    assert _panel.serve(['run'], apps_lifecycle.scenario, ()) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply['error'] == 'Close input did not terminate the hosted Hello World app'
    if cleanup_fails:
        assert 'error_code' not in reply and reply['diagnostics'] == {'cleanup_error': 'RuntimeError: cleanup failed'}
    else:
        assert reply['error_code'] == 'hello_app_close_timeout' and reply['diagnostics'] == {}


@pytest.mark.parametrize('helper', [_panel, _profile_volume], ids=['panel', 'profile_volume'])
def test_an_exception_without_text_still_gives_a_valid_envelope(monkeypatch, capsys, helper):
    from fone_testing.platforms.linux.scenarios import scenario_reply

    def scenario(request):
        raise TimeoutError()
    monkeypatch.setattr(helper.sys, 'stdin', io.StringIO('{}'))
    assert helper.serve(['run'], scenario, ()) == 1
    # The type names the failure: an empty error text would make the reply no envelope.
    reply = scenario_reply(capsys.readouterr().out.encode(), 1, 'x')
    assert reply['error'] == 'TimeoutError' and 'error_code' not in reply


# The isolated FlipCTL: a session leader that ignores SIGTERM and forks a child that ignores it too
# (SIG_IGN survives the fork); each records its pid. Only SIGKILL ends them.
TERM_IGNORING_SESSION = (
    'import os, signal, sys, time\n'
    'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
    'os.fork()\n'
    'with open(sys.argv[2], "a") as stream:\n'
    '    stream.write(str(os.getpid()) + "\\n")\n'
    'while True:\n'
    '    time.sleep(1)\n'
)


def test_an_interrupted_app_lifecycle_stops_its_isolated_session_and_deletes_its_home(monkeypatch, capsys, tmp_path):
    directory = tmp_path / 'fone-app-manager-qa-private'
    directory.mkdir()
    pids = tmp_path / 'pids.txt'
    started = []
    real_popen = subprocess.Popen

    def recorded():
        return [int(line) for line in pids.read_text().split()] if pids.exists() else []

    def popen(argv, *args, **kwargs):
        # Only the /usr/bin/flipctl launch is faked; every other start (ps included) is real.
        if argv[0] != '/usr/bin/flipctl':
            return real_popen(argv, *args, **kwargs)
        assert kwargs['start_new_session'] is True and kwargs['env']['HOME'] == str(directory)
        process = real_popen([sys.executable, '-I', '-c', TERM_IGNORING_SESSION, MARKER, str(pids)],
                             stdin=subprocess.DEVNULL, start_new_session=True)
        started.append(process)
        deadline = time.monotonic() + START_TIMEOUT
        while len(recorded()) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        return process

    def interrupted(*args):
        raise _panel.Interrupted('Application scenario interrupted; cleaning its owned resources')

    monkeypatch.setattr(_panel, 'service_environment', lambda: (os.getuid(), tmp_path / 'service-home', {}))
    monkeypatch.setattr(apps_lifecycle.tempfile, 'mkdtemp', lambda **kwargs: str(directory))
    monkeypatch.setattr(apps_lifecycle.subprocess, 'Popen', popen)
    monkeypatch.setattr(apps_lifecycle, 'verify_isolated_privileges', lambda *args: None)
    monkeypatch.setattr(_panel.Panel, 'installed_apps', lambda self: [])
    monkeypatch.setattr(apps_lifecycle, 'app_lifecycle_in', interrupted)
    if not Path('/proc').is_dir():
        # No /proc to scan for the session (macOS): the recorded fakes that still run are the session.
        monkeypatch.setattr(apps_lifecycle, 'owned_session_processes',
                            lambda session, uid, home: [pid for pid in recorded() if alive(pid)])
    monkeypatch.setattr(_panel.sys, 'stdin', io.StringIO('{}'))
    try:
        code = _panel.serve(['run'], apps_lifecycle.scenario, ())
        reply = json.loads(capsys.readouterr().out)
        assert code == 1 and reply['error_code'] == 'interrupted', reply
        assert [row['status'] for row in reply['steps']
                if row['title'] == 'Stop the isolated FlipCTL session and delete its private home'] == ['passed']
        assert len(started) == 1 and len(recorded()) == 2, reply
        assert not directory.exists()
        assert [pid for pid in recorded() if alive(pid)] == []
    finally:
        for pid in recorded():
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        for process in started:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=30)
