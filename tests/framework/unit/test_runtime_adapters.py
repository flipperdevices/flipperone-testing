"""Component contracts with fake transports; native reporting is checked too."""
from contextlib import contextmanager
import json
from pathlib import Path
import shlex
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fone_testing.runtime.context import RunContext as Suite
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.platforms.linux.client import LinuxIdentity
from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.platforms.linux.wifi import WifiNetwork


def controller(path):
    suite = Suite(SimpleNamespace(output=path, started_at=None, timeout_seconds=300))
    suite.resources.reporting = Reporting(Sanitizer(), enabled=False)
    return suite


@pytest.mark.parametrize('state', ['quarantined', 'interrupted'])
@pytest.mark.parametrize('operation', ['reboot', 'mcu', 'ssh', 'upload', 'extract', 'download', 'background'])
def test_retained_clients_cannot_dispatch_after_the_controller_is_blocked(tmp_path, state, operation):
    suite = controller(tmp_path)
    suite.resources.network = {'address': '192.0.2.10', 'username': 'user'}
    dut, shell = suite.dut, suite.resources.shell
    setattr(suite.resources, state, 'unconfirmed restoration' if state == 'quarantined' else True)
    def background():
        with shell.background(['true'], 'blocked-background', 10):
            pytest.fail('A blocked background process started')
    actions = {
        'reboot': dut.linux.request_reboot,
        'mcu': lambda: dut.mcu.command('desktop start cpu_app_start'),
        'ssh': lambda: shell.run(['true'], 'blocked-ssh'),
        'upload': lambda: shell.upload('/var/tmp/owned', b'data', 'blocked-upload'),
        'extract': lambda: shell.extract(tmp_path / 'unused.tar', '/var/tmp/owned', 'blocked-extract'),
        'download': lambda: shell.download(['true'], tmp_path / 'download', 'blocked-download'),
        'background': background,
    }
    with patch('fone_testing.infrastructure.transports.commands.run_process') as run, \
            patch('fone_testing.infrastructure.transports.commands.subprocess.Popen') as start:
        with pytest.raises(Failure, match='quarantined|interrupted'):
            actions[operation]()
    run.assert_not_called()
    start.assert_not_called()
    assert not (tmp_path / 'download').exists()


def test_blocked_transport_allows_only_explicit_diagnostics_and_owner_cleanup(tmp_path):
    from fone_testing.runtime.errors import cleanup_access
    suite = controller(tmp_path)
    suite.resources.network = {'address': '192.0.2.10', 'username': 'user'}
    suite.resources.quarantined = 'unconfirmed restoration'
    with patch('fone_testing.infrastructure.transports.commands.run_process',
               return_value=SimpleNamespace(returncode=0, stdout=b'')) as invoked:
        suite.resources.shell.run(['cat', '/proc/uptime'], 'diagnostic', purpose='diagnostic')
        suite.resources.shell.run(['rm', '-f', '/var/tmp/owned'], 'cleanup', purpose='cleanup')
        with cleanup_access(suite.resources):
            suite.resources.shell.run(['true'], 'owner-finalizer')
        with pytest.raises(Failure, match='quarantined'):
            suite.dut.linux.request_reboot()
    assert invoked.call_count == 3 and not suite.resources.cleanup_active


def test_ssh_transport_quotes_arguments_and_keeps_password_out_of_evidence(tmp_path):
    suite = controller(tmp_path)
    suite.resources.network = {'address': '192.0.2.10', 'username': 'user', 'password': 'private-login-value'}
    value = 'spaces; $(must not execute) "quotes"'
    with patch('fone_testing.infrastructure.transports.commands.run_process', return_value=SimpleNamespace(
            returncode=0, stdout=b'private-login-value')) as invoked:
        suite.resources.shell.run(['printf', '%s', value], 'quoting', timeout=25)
    argv = invoked.call_args.args[0]
    assert shlex.split(argv[-1]) == ['printf', '%s', value]
    assert 'private-login-value' not in json.dumps(argv)
    assert suite.resources.env['SSHPASS'] == 'private-login-value'
    assert invoked.call_args.kwargs['timeout'] <= 25
    assert 'private-login-value' not in (tmp_path / 'quoting.log').read_text()


def test_linux_component_returns_identity_facts_without_choosing_test_expectations(tmp_path):
    suite = controller(tmp_path)
    value = {'BUILD_ID': 'build-42', 'kernel': 'kernel-42', 'profile': 'Desktop',
             'arch': 'aarch64', 'boot_id': 'current-boot'}
    with patch.object(suite.resources.shell, 'run', return_value=SimpleNamespace(stdout=json.dumps(value).encode())):
        observed = suite.dut.linux.identity('identity')
    assert isinstance(observed, LinuxIdentity)
    assert observed.build_id == 'build-42'
    assert observed.as_dict() == value


@pytest.mark.parametrize('check', [True, False])
def test_ssh_connection_loss_is_distinct_from_a_remote_check_failure(tmp_path, check):
    suite = controller(tmp_path)
    suite.resources.network = {'address': '192.0.2.10', 'username': 'user'}
    with patch('fone_testing.infrastructure.transports.commands.run_process', return_value=SimpleNamespace(returncode=255, stdout=b'connection lost')):
        with pytest.raises(ConnectionLost):
            suite.resources.shell.run(['true'], 'disconnected', check=check)
    with patch('fone_testing.infrastructure.transports.commands.run_process', return_value=SimpleNamespace(returncode=1, stdout=b'check failed')):
        with pytest.raises(Failure) as caught:
            suite.resources.shell.run(['false'], 'failed')
    assert not isinstance(caught.value, ConnectionLost)


@pytest.mark.parametrize('status,returncode,monitor_error', [
    ('pass', 0, None), ('error', 1, None),
    ('error', 0, None), ('error', 1, 'DUT boot_id changed'),
])
def test_workload_returns_verification_and_monitoring_observations(tmp_path, status, returncode, monitor_error):
    suite = controller(tmp_path)
    value = {'status': status, 'error': 'computation failed', 'telemetry': {'error': monitor_error}}
    response = SimpleNamespace(returncode=returncode, stdout=json.dumps(value).encode())
    with patch.object(suite.resources.shell, 'run', return_value=response) as invoked:
        assert suite.dut.linux.workloads.cpu(seconds=12) == {**value, 'exit_code': returncode}
    assert invoked.call_args.kwargs['check'] is False


def test_wifi_component_sends_network_credentials_only_as_stdin(tmp_path):
    suite = controller(tmp_path)
    requests = []
    def run(argv, label, *, input, **kwargs):
        request = json.loads(input)
        requests.append((argv, request))
        rows = [{**{name: ap[name] for name in ('ssid', 'security', 'band', 'bssid')},
                 'interface': 'wlan0', 'address': '172.31.250.10', 'channel': 1,
                 'seconds': 1.0, 'gateway_ping_exit_code': 0, 'routes_before': [], 'routes_after': []}
                for ap in request['aps']]
        return SimpleNamespace(returncode=0, stdout=json.dumps({'status': 'passed', 'connections': rows,
            'restoration': {'radio': 'enabled', 'autoconnect': 'yes',
                            'temporary_profiles_removed': len(rows)}}).encode())
    ap = WifiNetwork('Example', 'wpa2', '2ghz', '02:00:00:00:00:01',
                     '172.31.250.1', '172.31.250.0/24', passphrase='private-wifi-value')
    suite.resources.reporting.register_secret(ap.passphrase)
    with patch.object(suite.resources.shell, 'upload') as upload, patch.object(suite.resources.shell, 'run', side_effect=run):
        connection = suite.dut.linux.wifi.connect(ap)
        switched = suite.dut.linux.wifi.switch(ap, ap)
        assert connection['connections'][0]['bssid'] == ap.bssid
        assert connection['exit_code'] == 0
        assert len(switched['connections']) == 2
        assert upload.call_count == 1
        assert 'private-wifi-value' not in repr(ap)
    assert len(requests) == 2
    for argv, request in requests:
        assert 'private-wifi-value' not in json.dumps(argv)
        assert request['aps'][0]['passphrase'] == 'private-wifi-value'
