"""Case outcomes never suppress another case; actual runtime readiness can retry."""
from contextlib import contextmanager
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from fone_testing.domains.boot import parsers
from fone_testing.execution.qualification_state import NightlyState
from fone_testing.runtime.errors import ConnectionLost, Failure


def item(name='feature', checkpoint=None, requires=('candidate-ready', 'linux-online'), platform=None):
    marks = {
        'nightly_phase': SimpleNamespace(args=('smoke-and-tools',)),
        'nightly_requires': SimpleNamespace(args=requires),
    }
    if checkpoint:
        marks['fone_checkpoint'] = SimpleNamespace(args=(checkpoint,))
    if platform:
        marks['fone_platform'] = SimpleNamespace(args=(platform,))
    return SimpleNamespace(nodeid=name, originalname=name,
        get_closest_marker=marks.get,
        iter_markers=lambda kind: [marks[kind]] if kind in marks else [])


def controller(tmp_path):
    @contextmanager
    def phase(name):
        yield
    suite = SimpleNamespace(output=tmp_path, phase=phase, deadline=time.time() + 60, results=[],
        network={'address': '192.0.2.10'},
        dut=SimpleNamespace(lab=SimpleNamespace(switch_runtime=Mock())))
    return NightlyState(suite)


@pytest.mark.parametrize('status', ['failed', 'skipped', 'not-run'])
def test_previous_verdict_does_not_gate_an_available_resource(tmp_path, status):
    state = controller(tmp_path)
    state.prerequisites['candidate-ready'] = {'status': status, 'reason': 'Earlier identity check'}
    state.begin(item())
    state.suite.dut.lab.switch_runtime.assert_not_called()
    assert not state.blocked_cases


def test_later_case_retries_failed_runtime_acquisition(tmp_path):
    state = controller(tmp_path)
    state.suite.network = None
    def ready(runtime):
        if state.suite.dut.lab.switch_runtime.call_count == 1:
            raise Failure('Temporary lease readiness failure')
        state.suite.network = {'address': '192.0.2.11'}
    state.suite.dut.lab.switch_runtime.side_effect = ready
    with pytest.raises(Failure, match='Current case could not acquire linux runtime'):
        state.begin(item('first'))
    state.begin(item('second'))
    assert state.suite.dut.lab.switch_runtime.call_count == 2
    assert 'second' not in state.blocked_cases


def test_standalone_requires_verified_cpu_off_state_even_without_provider(tmp_path):
    state = controller(tmp_path)
    def ready(runtime):
        assert runtime == 'mcu-standalone'
        state.suite.network = None
        state.suite.desktop_parser = parsers.standalone_desktop
    state.suite.dut.lab.switch_runtime.side_effect = ready
    state.begin(item('first', checkpoint='mcu-standalone'))
    state.begin(item('second', checkpoint='mcu-standalone'))
    state.suite.dut.lab.switch_runtime.assert_called_once_with('mcu-standalone')


def test_connection_loss_invalidates_address_and_next_case_reacquires(tmp_path):
    state = controller(tmp_path)
    current = item('transport')
    state.record(current, SimpleNamespace(start=1, stop=2, failed=True, skipped=False, when='call'),
                 ConnectionLost('Temporary SSH disconnect'))
    assert state.suite.network is None
    state.begin(item('next'))
    state.suite.dut.lab.switch_runtime.assert_called_once_with('linux')


def test_deadline_is_explicit_setup_failure_without_a_skip(tmp_path):
    state = controller(tmp_path)
    state.suite.deadline = 0
    with pytest.raises(pytest.fail.Exception, match='Overall qualification deadline reached'):
        state.begin(item())
    state.suite.dut.lab.switch_runtime.assert_not_called()


@pytest.mark.parametrize('platform,requires', [('mcu', ('linux-rebooted',)), (None, ('linux-rebooted',))])
def test_mcu_and_host_usb_remain_independent_of_linux_readiness(tmp_path, platform, requires):
    state = controller(tmp_path)
    state.suite.network = None
    state.suite.dut.lab.switch_runtime.side_effect = Failure('Linux cannot boot')
    state.begin(item('independent', platform=platform, requires=requires))
    state.suite.dut.lab.switch_runtime.assert_not_called()
