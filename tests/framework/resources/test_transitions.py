"""Runtime changes use fresh fo-lab evidence and discard stale SSH access."""
import json
from types import SimpleNamespace

import pytest

from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure


def context(tmp_path):
    ctx = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=600))
    ctx.resources.network = {'address': '192.0.2.1', 'username': 'old'}
    return ctx


def test_transitions_require_cpu_off_and_refresh_linux_access(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    lease_path = tmp_path / 'lease.json'
    monkeypatch.setenv('FO_LEASE', str(lease_path))
    states = []

    def command(argv, label, **kwargs):
        assert ctx.resources.network is None
        assert argv[:3] == ['fo', 'state', 'dut0']
        assert kwargs['timeout'] == 240
        state = argv[3]
        states.append(state)
        path = tmp_path / ('runtime-' + state + '.json')
        path.write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': state},
                                    'password': 'private-runtime-password'}))
        lease_path.write_text(json.dumps({'duts': [{'name': 'dut0', 'state': state,
            'uarts': dict.fromkeys(('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'), {}),
            'usb': {'dut': {}}, 'network': {'address': '192.0.2.2', 'username': 'new'}}]}))

    ctx.resources.commands.run = command
    ctx.lab.switch_runtime('mcu-standalone')
    assert ctx.resources.network is None
    assert ctx.resources.runtime_state == 'mcu-standalone'
    ctx.lab.switch_runtime('linux')
    assert ctx.resources.runtime_state == 'linux'
    assert ctx.resources.network == {'address': '192.0.2.2', 'username': 'new'}
    assert states == ['mcu-standalone', 'linux']
    assert all('private-runtime-password' not in path.read_text()
               for path in tmp_path.glob('runtime-*.json'))


@pytest.mark.parametrize('failure', ['missing', 'partial', 'wrong-state', 'not-ok', 'command-failed'])
def test_failed_transition_cannot_reuse_old_report_or_ssh(tmp_path, failure):
    ctx = context(tmp_path)
    path = tmp_path / 'runtime-linux.json'
    path.write_text(json.dumps({'ok': True, 'report': {'ok': True, 'state': 'linux'}}))

    def command(*args, **kwargs):
        assert not path.exists()
        if failure == 'partial':
            path.write_text('{"password": "private-runtime-password"')
        elif failure in ('wrong-state', 'not-ok'):
            path.write_text(json.dumps({'ok': failure != 'not-ok', 'report': {
                'ok': True, 'state': 'mcu' if failure == 'wrong-state' else 'linux'}}))
        elif failure == 'command-failed':
            raise Failure('Synthetic command failure')

    ctx.resources.commands.run = command
    with pytest.raises((Failure, OSError, ValueError)):
        ctx.lab.switch_runtime('linux')
    assert ctx.resources.network is None
    if failure in ('missing', 'partial', 'command-failed'):
        assert not path.exists()
