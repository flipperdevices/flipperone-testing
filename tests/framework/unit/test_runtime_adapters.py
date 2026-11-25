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

from tests.framework.fakes.scenario_shell import ScenarioShell
from tests.framework.fakes.wifi import FakeBroker
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_tools import printed
from fone_testing.runtime.context import RunContext as Suite
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.platforms.linux.client import LinuxIdentity
from fone_testing.runtime.errors import ConnectionLost, Failure, LoadMonitoringFailed
from fone_testing.infrastructure.equipment.mikrotik import MikroTik


def controller(path):
    suite = Suite(SimpleNamespace(output=path, started_at=None, timeout_seconds=300))
    suite.reporting = Reporting(Sanitizer(), enabled=False)
    return suite


def test_ssh_transport_quotes_arguments_and_keeps_password_out_of_evidence(tmp_path):
    suite = controller(tmp_path)
    suite.network = {'address': '192.0.2.10', 'username': 'user', 'password': 'private-login-value'}
    value = 'spaces; $(must not execute) "quotes"'
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=SimpleNamespace(
            returncode=0, stdout=b'private-login-value')) as invoked:
        suite.shell.run(['printf', '%s', value], 'quoting', timeout=25)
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
    with patch.object(suite.shell, 'run', return_value=SimpleNamespace(stdout=json.dumps(value).encode())):
        observed = suite.dut.linux.identity('identity')
    assert isinstance(observed, LinuxIdentity)
    assert observed.build_id == 'build-42'
    assert observed.as_dict() == value


@pytest.mark.parametrize('check', [True, False])
def test_ssh_connection_loss_is_distinct_from_a_remote_check_failure(tmp_path, check):
    suite = controller(tmp_path)
    suite.network = {'address': '192.0.2.10', 'username': 'user'}
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=SimpleNamespace(returncode=255, stdout=b'connection lost')):
        with pytest.raises(ConnectionLost):
            suite.shell.run(['true'], 'disconnected', check=check)
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout=b'check failed')):
        with pytest.raises(Failure) as caught:
            suite.shell.run(['false'], 'failed')
    assert not isinstance(caught.value, ConnectionLost)


@pytest.mark.parametrize('status,returncode,monitor_error,error_type', [
    ('pass', 0, None, None), ('error', 1, None, Failure),
    ('error', 0, None, Failure), ('error', 1, 'DUT boot_id changed', LoadMonitoringFailed),
])
def test_workload_guard_failure_is_distinct_from_a_product_failure(tmp_path, status, returncode, monitor_error, error_type):
    suite = controller(tmp_path / 'results')
    fake_bundle(tmp_path / 'tools')
    suite.args.tools_dir = str(tmp_path / 'tools')
    value = {'status': status, 'error': 'computation failed', 'telemetry': {'error': monitor_error}}
    # The launcher's envelope of that stage reply; a failed one at exit 0 is a protocol error.
    response = SimpleNamespace(returncode=returncode, stdout=printed(value))
    with patch.object(suite.shell, 'run', return_value=response) as invoked:
        if error_type:
            with pytest.raises(error_type) as caught:
                suite.dut.compute.cpu()
            assert isinstance(caught.value, LoadMonitoringFailed) == bool(monitor_error)
        else:
            assert suite.dut.compute.cpu() == value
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
    with patch.object(suite.shell, 'run'), \
            patch.object(suite.dut.linux, '_identity', side_effect=[Failure('rebooting'), identity]), \
            patch('fone_testing.domains.boot.operations.time.sleep'):
        result = suite.dut.boot.reboot({'BUILD_ID': '42', 'kernel': 'kernel', 'profile': 'Desktop'}, 'old-boot')
    assert result == identity
    assert names == ['Restart Linux and wait for the selected image']


def test_each_reboot_attempt_uses_its_own_transient_unit_after_request_failure(tmp_path):
    suite = controller(tmp_path)
    identity = LinuxIdentity('42', 'kernel', 'Desktop', 'aarch64', 'new-boot')
    expected = {'BUILD_ID': '42', 'kernel': 'kernel', 'profile': 'Desktop'}
    with patch.object(suite.shell, 'run', side_effect=[Failure('request failed'), None]) as request, \
            patch.object(suite.dut.linux, '_identity', return_value=identity), \
            patch('fone_testing.domains.boot.operations.time.sleep'):
        with pytest.raises(Failure, match='request failed'):
            suite.dut.boot.reboot(expected, 'old-boot')
        assert suite.dut.boot.reboot(expected, 'old-boot') == identity
    units = [next(value for value in call.args[0] if value.startswith('--unit='))
             for call in request.call_args_list]
    assert len(set(units)) == 2
    assert all(value.startswith('--unit=fone-nightly-reboot-' + suite.run_id + '-') for value in units)


def test_wifi_component_uses_owned_aps_and_sends_credentials_only_as_stdin(tmp_path):
    suite = controller(tmp_path)
    requests = []

    def reply(launch, input, label):
        request = json.loads(input)
        requests.append((launch, request))
        rows = [{**{name: ap[name] for name in ('ssid', 'security', 'band', 'bssid')},
                 'interface': 'wlan0', 'address': '172.31.250.10', 'channel': 1,
                 'seconds': 1.0, 'gateway_ping': 'passed', 'default_route_unchanged': True}
                for ap in request['aps']]
        value = {'connections': rows,
                 'restoration': {'radio': 'enabled', 'autoconnect': 'yes', 'temporary_profiles_removed': len(rows)}}
        return 0, json.dumps({'status': 'passed', 'value': value, 'error': None, 'diagnostics': {},
                              'steps': []}).encode()
    shell = ScenarioShell(reply=reply)
    suite.shell = shell
    with MikroTik(FakeBroker(), register_secret=suite.reporting.register_secret) as router:
        ap = router.create('Example', passphrase='private-wifi-value')
        connection = suite.dut.wifi.connect(ap)
        # The file is in the fake root now: the next call is checked and started, not delivered.
        assert [call.options['path'] for call in shell.uploads()] == [suite.remote + '/scenarios/wifi.py']
        switched = suite.dut.wifi.switch(ap, ap)
        assert connection.bssid == ap.bssid
        assert len(switched) == 2
        assert len(shell.uploads()) == 1
        assert '_controller' not in asdict(ap)
    assert len(shell.runs()) == 3 and len(requests) == 2
    for call in shell.runs():
        assert 'private-wifi-value' not in json.dumps(call.argv)
        assert json.loads(call.input)['aps'][0]['passphrase'] == 'private-wifi-value'
    for launch, request in requests:
        assert launch == ['python3', '-B', suite.remote + '/scenarios/wifi.py', 'join']


def test_workload_upload_contains_only_the_tool_bundle_and_removes_local_archive(tmp_path, monkeypatch):
    suite = controller(tmp_path / 'results')
    tools = tmp_path / 'tools'
    tools.mkdir()
    (tools / 'manifest.json').write_text('{}')
    (tools / 'SHA256SUMS').write_text('')
    suite.args.tools_dir = str(tools)
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    archives = []
    def extract(path, *args, **kwargs):
        archives.append(path)
        with tarfile.open(path) as archive:
            names = archive.getnames()
        # The scenario files are delivered by the scenario runner; no device program rides in the tool tar.
        assert sorted(names) == ['tools', 'tools/SHA256SUMS', 'tools/manifest.json']
        assert not [name for name in names if name.endswith('.py') and not name.startswith('tools/')]
    # The bundle check finds no bundle, then the delivered one.
    checks = iter([SimpleNamespace(returncode=95), SimpleNamespace(returncode=0)])
    run = lambda argv, *args, **kwargs: next(checks) if argv[:2] == ['sh', '-c'] else SimpleNamespace(returncode=0)
    with patch.object(suite.dut.workloads, 'validate_bundle', return_value=tools), \
            patch.object(suite.shell, 'extract', side_effect=extract), \
            patch.object(suite.shell, 'run', side_effect=run), patch.object(suite.shell, 'script'):
        suite.dut.workloads.install('kernel')
    assert len(archives) == 1 and not Path(archives[0]).exists()
