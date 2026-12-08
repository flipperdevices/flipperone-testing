"""Lease access and fo-lab readiness with a fake command transport."""
import json
from types import SimpleNamespace

import pytest

from fone_testing.infrastructure.lab import lease as lab_lease
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure


def test_lease_path_follows_the_environment_at_the_time_of_the_call(tmp_path, monkeypatch):
    monkeypatch.delenv('FO_LEASE', raising=False)
    assert lab_lease.lease_path() == '/run/fo/lease.json'
    path = tmp_path / 'lease.json'
    path.write_text('{"lease": "lease-1"}')
    monkeypatch.setenv('FO_LEASE', str(path))
    assert lab_lease.lease_path() == str(path)
    assert lab_lease.read_lease() == {'lease': 'lease-1'}


def test_leased_dut_is_selected_by_name():
    dut = {'name': 'dut0', 'state': 'linux'}
    assert lab_lease.leased_dut({'duts': [{'name': 'dut1'}, dut]}) is dut
    assert lab_lease.leased_dut({'duts': [{'name': 'dut1'}]}) == {}
    assert lab_lease.leased_dut({}) == {}


def test_passwords_are_collected_from_every_dut_and_malformed_entries_are_skipped():
    lease = {'duts': [{'network': {'password': 'first'}}, {'network': {'password': 'second'}},
                      {'network': {'password': ''}}, {'network': {'password': 7}},
                      {'network': None}, {}, 'not an entry']}
    assert lab_lease.lease_passwords(lease) == ['first', 'second']
    assert lab_lease.lease_passwords({}) == []


def test_ssh_network_is_returned_unchanged_when_it_is_safe_to_use():
    network = {'address': '192.0.2.10', 'username': 'user', 'password': 'private'}
    assert lab_lease.ssh_network({'network': network}) is network
    assert lab_lease.ssh_network({'network': {'address': '2001:db8::1', 'username': '_svc-1'}})


@pytest.mark.parametrize('network,message', [
    (None, 'no SSH connection'),
    ({'address': '192.0.2.10'}, 'no SSH connection'),
    ({'username': 'user'}, 'no SSH connection'),
    ({'address': 'dut.example', 'username': 'user'}, 'not a literal IP address'),
    ({'address': '192.0.2.10 -oProxyCommand=id', 'username': 'user'}, 'not a literal IP address'),
    ({'address': '192.0.2.10', 'username': '-oProxyCommand=id'}, 'Invalid SSH username'),
    ({'address': '192.0.2.10', 'username': 'Root'}, 'Invalid SSH username'),
])
def test_unusable_ssh_network_is_a_failure_with_a_clear_message(network, message):
    with pytest.raises(Failure, match=message):
        lab_lease.ssh_network({'network': network})


def context(tmp_path):
    ctx = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=600))
    ctx.resources.secrets.append('private-login')
    return ctx


def test_ready_returns_the_fresh_report_and_leaves_a_scrubbed_copy(tmp_path):
    ctx = context(tmp_path)
    path = tmp_path / 'ready.json'
    path.write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': 'mcu'}, 'stale': True}))
    calls = []

    def command(argv, label, **kwargs):
        assert not path.exists()
        calls.append((argv, label, kwargs))
        path.write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': 'mcu'},
                                    'password': 'another-secret', 'banner': 'login private-login'}))

    ctx.resources.commands.run = command
    response = ctx.lab.ready('mcu', path)
    assert calls == [(['fo', 'state', 'dut0', 'mcu', '--report', str(path)], 'initial-state', {'timeout': 240})]
    assert response['report'] == {'ok': True, 'state': 'mcu'}
    assert response['password'] == 'another-secret'
    stored = path.read_text()
    assert 'stale' not in stored and 'another-secret' not in stored and 'private-login' not in stored


@pytest.mark.parametrize('report', [
    {'ok': False, 'report': {'ok': True, 'state': 'mcu'}},
    {'ok': True, 'report': {'ok': False, 'state': 'mcu'}},
    {'ok': True, 'report': {'ok': True, 'state': 'linux'}},
    {'ok': True},
])
def test_ready_rejects_a_report_of_another_or_failed_state_but_keeps_it_scrubbed(tmp_path, report):
    ctx = context(tmp_path)
    path = tmp_path / 'ready.json'
    ctx.resources.commands.run = lambda *args, **kwargs: path.write_text(json.dumps({**report, 'token': 'private-token'}))
    with pytest.raises(Failure, match='did not prepare the requested runtime state: mcu'):
        ctx.lab.ready('mcu', path)
    assert 'private-token' not in path.read_text()


def test_ready_removes_a_report_it_cannot_scrub(tmp_path):
    ctx = context(tmp_path)
    path = tmp_path / 'ready.json'
    ctx.resources.commands.run = lambda *args, **kwargs: path.write_text('{"password": "private-login"')
    with pytest.raises(ValueError):
        ctx.lab.ready('mcu', path)
    assert not path.exists()


def recorded(ctx, returncode=0, write=None):
    calls = []

    def run(argv, label, **options):
        calls.append((argv, label, options))
        if write:
            write(argv)
        return SimpleNamespace(returncode=returncode, stdout=b'reply')
    ctx.resources.commands.run = run
    return calls


def test_every_request_to_fo_lab_is_one_documented_command_line(tmp_path):
    ctx = context(tmp_path)
    calls = recorded(ctx)
    lab = ctx.lab
    lab.upload('the MCU image', tmp_path / 'mcu.uf2', 'upload-mcu', timeout=60)
    assert lab.mcu_cli('i2c search main', 'mcu-before-i2c', 30).stdout == b'reply'
    lab.await_console_login(60)
    lab.wait_usb()
    assert calls == [
        (['fo', 'upload', str(tmp_path / 'mcu.uf2')], 'upload-mcu', {'timeout': 60}),
        (['fo', 'uart', 'dut0', 'mcu-cli', 'i2c search main', '--timeout', '30'], 'mcu-before-i2c',
         {'timeout': 40, 'shown': 'i2c search main', 'via': ['fo uart mcu-cli']}),
        # No line after the UART name: the console is only read.
        (['fo', 'uart', 'dut0', 'cpu-console', '--timeout', '60', '--expect', 'login: '],
         'await-console-login', {'timeout': 70, 'check': False}),
        (['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', {'timeout': 35, 'check': False}),
    ]


def test_a_console_without_a_login_prompt_is_a_failure(tmp_path):
    ctx = context(tmp_path)
    recorded(ctx, returncode=1)
    with pytest.raises(Failure, match='No login prompt on the CPU console within 60 seconds'):
        ctx.lab.await_console_login(60)


def test_prepare_returns_the_report_and_keeps_only_a_scrubbed_copy(tmp_path):
    ctx = context(tmp_path)
    report = tmp_path / 'prepared.json'
    report.write_text('{"ok": true, "stale": true}')
    calls = recorded(ctx, write=lambda argv: report.write_text(json.dumps(
        {'ok': True, 'lease': {'duts': [{'network': {'password': 'private-login'}}]}})))
    prepared = ctx.lab.prepare(tmp_path / 'candidate.json', report)
    assert calls == [(['fo', 'prepare', 'dut0', '--manifest', str(tmp_path / 'candidate.json'), '--state', 'linux',
                       '--report', str(report)], 'prepare', {'timeout': 1500})]
    assert prepared['ok'] is True and 'stale' not in prepared
    assert 'private-login' not in report.read_text()


def test_a_failed_prepare_does_not_leave_credentials_or_a_stale_report(tmp_path):
    ctx = context(tmp_path)
    report = tmp_path / 'prepared.json'

    def fail(argv, label, **options):
        report.write_text(json.dumps({'ok': False, 'lease': {'duts': [{'network': {'password': 'private-login'}}]}}))
        raise Failure('prepare: exit 1: See sanitized controller evidence')
    ctx.resources.commands.run = fail
    with pytest.raises(Failure, match='prepare: exit 1'):
        ctx.lab.prepare(tmp_path / 'candidate.json', report)
    assert 'private-login' not in report.read_text()


def test_only_the_lab_adapter_runs_fo():
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    adapter = root / 'src/fone_testing/infrastructure/lab/client.py'
    elsewhere = []
    for path in [*(root / 'src').rglob('*.py'), *(root / 'tools').rglob('*.py'), *(root / 'tests/product').rglob('*.py')]:
        if path == adapter:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (isinstance(node, (ast.List, ast.Tuple)) and node.elts and isinstance(node.elts[0], ast.Constant)
                    and node.elts[0].value == 'fo'):
                elsewhere.append(f'{path.relative_to(root)}:{node.lineno}')
    assert not elsewhere, 'fo is run outside the lab adapter: ' + ', '.join(elsewhere)
