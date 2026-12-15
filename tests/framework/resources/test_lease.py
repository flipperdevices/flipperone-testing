"""Lease access and fo-lab readiness with a fake command transport."""
import json
from pathlib import Path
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

    def command(argv, label, **kwargs):
        assert not path.exists()
        path.write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': 'mcu'},
                                    'password': 'another-secret', 'banner': 'login private-login'}))

    ctx.resources.commands.run = command
    response = ctx.lab.ready('mcu', path)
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


def test_a_console_without_a_login_prompt_is_a_failure(tmp_path):
    ctx = context(tmp_path)
    ctx.resources.commands.run = lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=b'reply')
    with pytest.raises(Failure, match='No login prompt on the CPU console within 60 seconds'):
        ctx.lab.await_console_login(60)


def test_prepare_returns_the_report_and_keeps_only_a_scrubbed_copy(tmp_path):
    ctx = context(tmp_path)
    report = tmp_path / 'prepared.json'
    report.write_text('{"ok": true, "stale": true}')

    def prepare(*args, **kwargs):
        assert not report.exists()
        report.write_text(json.dumps({'ok': True, 'lease': {'duts': [{'network': {'password': 'private-login'}}]}}))
        return SimpleNamespace(returncode=0)

    ctx.resources.commands.run = prepare
    prepared = ctx.lab.prepare(tmp_path / 'candidate.json', report)
    assert prepared['ok'] is True and 'stale' not in prepared
    assert 'private-login' not in report.read_text()


def test_a_failed_prepare_does_not_leave_credentials_or_a_stale_report(tmp_path):
    ctx = context(tmp_path)
    report = tmp_path / 'prepared.json'

    candidate = tmp_path / 'candidate.json'
    candidate.write_text(json.dumps({'mcu': {'symbols': {}}}))

    def fail(argv, label, **options):
        report.write_text(json.dumps({'ok': False, 'lease': {'duts': [{'network': {'password': 'private-login'}}]}}))
        return SimpleNamespace(returncode=1)
    ctx.resources.commands.run = fail
    with pytest.raises(Failure, match='prepare: exit 1'):
        ctx.lab.prepare(candidate, report)
    assert 'private-login' not in report.read_text()


def test_prepare_omits_only_symbols_after_legacy_manifest_rejection(tmp_path):
    ctx = context(tmp_path)
    path, report = tmp_path / 'candidate.json', tmp_path / 'prepared.json'
    candidate = {'linux': {'sha256': 'b' * 64}, 'mcu': {
        'format': 'uf2', 'sha256': 'a' * 64, 'expect': {'rp2350_firmware_commit': 'abcdef12'},
        'symbols': {'sha256': 'c' * 64, 'target': '2', 'revision': 'abcdef12' * 5}}}
    path.write_text(json.dumps(candidate))
    rejection = {'ok': False, 'error': 'mcu: requires sha256, format, expect'}
    attempts = []

    def prepare(argv, label, **options):
        assert not report.exists()
        attempts.append(json.loads(Path(argv[argv.index('--manifest') + 1]).read_text()))
        if len(attempts) == 1:
            report.write_text(json.dumps(rejection))
            return SimpleNamespace(returncode=1)
        report.write_text(json.dumps({'ok': True, 'report': {'manifest': attempts[-1]}}))

    ctx.resources.commands.run = prepare
    prepared = ctx.lab.prepare(path, report)
    assert json.loads(path.read_text()) == candidate
    expected = json.loads(path.read_text())
    del expected['mcu']['symbols']
    assert attempts == [candidate, expected]
    assert prepared['report']['manifest'] == expected
    assert prepared['symbols_rejection'] == rejection
    assert json.loads(report.read_text()) == prepared


@pytest.mark.parametrize('error,extra,code', [
    ('MCU write failed', {}, 1),
    ('mcu: requires sha256, format, expect', {'report': {'steps': []}}, 1),
    ('mcu: requires sha256, format, expect', {}, 2),
])
def test_prepare_never_retries_other_failures(tmp_path, error, extra, code):
    ctx = context(tmp_path)
    path, report = tmp_path / 'candidate.json', tmp_path / 'prepared.json'
    path.write_text(json.dumps({'mcu': {'sha256': 'a' * 64, 'format': 'uf2', 'expect': {}, 'symbols': {}}}))
    calls = []

    def fail(argv, label, **options):
        calls.append(argv)
        report.write_text(json.dumps({'ok': False, 'error': error, **extra}))
        return SimpleNamespace(returncode=code)

    ctx.resources.commands.run = fail
    with pytest.raises(Failure, match='prepare: exit'):
        ctx.lab.prepare(path, report)
    assert len(calls) == 1
