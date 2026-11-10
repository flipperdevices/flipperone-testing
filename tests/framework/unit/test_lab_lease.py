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
    ctx.secrets.append('private-login')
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

    ctx.commands.run = command
    response = ctx.dut.lab.ready('mcu', path)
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
    ctx.commands.run = lambda *args, **kwargs: path.write_text(json.dumps({**report, 'token': 'private-token'}))
    with pytest.raises(Failure, match='did not prepare the requested runtime state: mcu'):
        ctx.dut.lab.ready('mcu', path)
    assert 'private-token' not in path.read_text()


def test_ready_removes_a_report_it_cannot_scrub(tmp_path):
    ctx = context(tmp_path)
    path = tmp_path / 'ready.json'
    ctx.commands.run = lambda *args, **kwargs: path.write_text('{"password": "private-login"')
    with pytest.raises(ValueError):
        ctx.dut.lab.ready('mcu', path)
    assert not path.exists()
