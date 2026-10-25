"""Component contracts with fake transports; native reporting is checked too."""
from contextlib import contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import shlex
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fake_wifi import FakeBroker
from nightly.run import Suite
from reporting.pytest_plugin import Reporting
from reporting.sanitize import Sanitizer
from system_tests.components.linux import LinuxIdentity
from system_tests.errors import ConnectionLost, Failure, LoadMonitoringFailed
from system_tests.wifi import MikroTik


def controller(path):
    suite = Suite(SimpleNamespace(output=path, started_at=None, timeout_seconds=300))
    suite.reporting = Reporting(Sanitizer(), enabled=False)
    return suite


def test_ssh_transport_quotes_arguments_and_keeps_password_out_of_evidence(tmp_path):
    suite = controller(tmp_path)
    suite.network = {'address': '192.0.2.10', 'username': 'user', 'password': 'private-login-value'}
    value = 'spaces; $(must not execute) "quotes"'
    with patch('system_tests.transport.subprocess.run', return_value=SimpleNamespace(
            returncode=0, stdout=b'private-login-value')) as invoked:
        suite.dut._shell.run(['printf', '%s', value], 'quoting', timeout=25)
    argv = invoked.call_args.args[0]
    assert shlex.split(argv[-1]) == ['printf', '%s', value]
    assert 'private-login-value' not in json.dumps(argv)
    assert suite.env['SSHPASS'] == 'private-login-value'
    assert invoked.call_args.kwargs['timeout'] <= 25
    assert 'private-login-value' not in (tmp_path / 'quoting.log').read_text()


def test_linux_component_returns_identity_facts_without_choosing_test_expectations(tmp_path):
    suite = controller(tmp_path)
    value = {'BUILD_ID': 'build-42', 'kernel': 'kernel-42', 'profile': 'Desktop',
             'arch': 'aarch64', 'boot_id': 'current-boot'}
    with patch.object(suite.dut._shell, 'run', return_value=SimpleNamespace(stdout=json.dumps(value).encode())):
        observed = suite.dut.linux.identity('identity')
    assert isinstance(observed, LinuxIdentity)
    assert observed.build_id == 'build-42'
    assert observed.as_dict() == value


@pytest.mark.parametrize('check', [True, False])
def test_ssh_connection_loss_is_distinct_from_a_remote_check_failure(tmp_path, check):
    suite = controller(tmp_path)
    suite.network = {'address': '192.0.2.10', 'username': 'user'}
    with patch('system_tests.transport.subprocess.run', return_value=SimpleNamespace(returncode=255, stdout=b'connection lost')):
        with pytest.raises(ConnectionLost):
            suite.dut._shell.run(['true'], 'disconnected', check=check)
    with patch('system_tests.transport.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout=b'check failed')):
        with pytest.raises(Failure) as caught:
            suite.dut._shell.run(['false'], 'failed')
    assert not isinstance(caught.value, ConnectionLost)


@pytest.mark.parametrize('status,returncode,monitor_error,error_type', [
    ('pass', 0, None, None), ('error', 1, None, Failure),
    ('error', 0, None, Failure), ('error', 1, 'DUT boot_id changed', LoadMonitoringFailed),
])
def test_workload_guard_failure_is_distinct_from_a_product_failure(tmp_path, status, returncode, monitor_error, error_type):
    suite = controller(tmp_path)
    value = {'status': status, 'error': 'computation failed', 'telemetry': {'error': monitor_error}}
    response = SimpleNamespace(returncode=returncode, stdout=json.dumps(value).encode())
    with patch.object(suite.dut._shell, 'run', return_value=response) as invoked:
        if error_type:
            with pytest.raises(error_type) as caught:
                suite.dut.workloads.cpu()
            assert isinstance(caught.value, LoadMonitoringFailed) == bool(monitor_error)
        else:
            assert suite.dut.workloads.cpu() == value
    assert invoked.call_args.kwargs['check'] is False


def test_reboot_polling_keeps_expected_connection_failures_inside_one_wait_step(tmp_path):
    suite = controller(tmp_path)
    names = []
    class Reporter:
        @contextmanager
        def step(self, title):
            names.append(title)
            yield
    suite.reporting = Reporter()
    identity = LinuxIdentity('42', 'kernel', 'Desktop', 'aarch64', 'new-boot')
    with patch.object(suite.dut._shell, 'run'), \
            patch.object(suite.dut.linux, '_identity', side_effect=[Failure('rebooting'), identity]), \
            patch('system_tests.components.linux.time.sleep'):
        result = suite.dut.linux.reboot({'BUILD_ID': '42', 'kernel': 'kernel', 'profile': 'Desktop'}, 'old-boot')
    assert result == identity
    assert names == ['Restart Linux and wait for the selected image']


def test_wifi_component_uses_owned_aps_and_sends_credentials_only_as_stdin(tmp_path):
    suite = controller(tmp_path)
    requests = []
    def run(argv, label, *, input, **kwargs):
        request = json.loads(input)
        requests.append((argv, request))
        rows = [{**{name: ap[name] for name in ('ssid', 'security', 'band', 'bssid')},
                 'interface': 'wlan0', 'address': '172.31.250.10', 'channel': 1,
                 'seconds': 1.0, 'gateway_ping': 'passed', 'default_route_unchanged': True}
                for ap in request['aps']]
        return SimpleNamespace(returncode=0, stdout=json.dumps({'status': 'passed', 'connections': rows,
            'restoration': {'radio': 'enabled', 'autoconnect': 'yes',
                            'temporary_profiles_removed': len(rows)}}).encode())
    with MikroTik(FakeBroker(), register_secret=suite.reporting.register_secret) as router, \
            patch.object(suite.dut._shell, 'upload') as upload, patch.object(suite.dut._shell, 'run', side_effect=run):
        ap = router.create('Example', passphrase='private-wifi-value')
        connection = suite.dut.wifi.connect(ap)
        switched = suite.dut.wifi.switch(ap, ap)
        assert connection.bssid == ap.bssid
        assert len(switched) == 2
        assert upload.call_count == 1
        assert '_controller' not in asdict(ap)
    assert len(requests) == 2
    for argv, request in requests:
        assert 'private-wifi-value' not in json.dumps(argv)
        assert request['aps'][0]['passphrase'] == 'private-wifi-value'


def test_workload_upload_contains_the_actual_dut_runner_and_removes_local_archive(tmp_path, monkeypatch):
    suite = controller(tmp_path / 'results')
    tools = tmp_path / 'tools'
    tools.mkdir()
    (tools / 'manifest.json').write_text('{}')
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    archives = []
    def extract(path, *args, **kwargs):
        archives.append(path)
        with tarfile.open(path) as archive:
            assert 'dut_runner.py' in archive.getnames()
            source = archive.extractfile('dut_runner.py').read()
            assert b'def main(' in source
    with patch.object(suite.dut.workloads, 'validate_bundle', return_value=tools), \
            patch.object(suite.dut._shell, 'extract', side_effect=extract), \
            patch.object(suite.dut._shell, 'run'), patch.object(suite.dut._shell, 'script'):
        suite.dut.workloads.install('kernel')
    assert len(archives) == 1 and not Path(archives[0]).exists()


def test_nightly_script_entrypoint_does_not_require_pythonpath():
    import os
    import subprocess
    import sys
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, 'nightly/run.py', '--help'],
                            cwd=root, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '--candidate-dir' in result.stdout
