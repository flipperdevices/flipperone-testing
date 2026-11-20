"""Case outcomes never suppress another case; actual runtime readiness can retry."""
from contextlib import contextmanager
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from fone_testing.domains.boot import parsers
from fone_testing.execution import qualification_state
from fone_testing.execution.qualification_state import NightlyState
from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.pytest_plugin.resource_skips import MissingRemovableMedia


def item(name='feature', checkpoint=None, requires=('candidate-ready', 'linux-online'), platform=None,
         phase='smoke-and-tools'):
    marks = {
        'nightly_phase': SimpleNamespace(args=(phase,)),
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


def test_expected_failure_completes_its_check_and_a_plain_skip_does_not(tmp_path):
    state = controller(tmp_path)
    known, optional = item('known-defect'), item('optional')
    state.record(known, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when='call',
                                        wasxfail='flipperone-project#82: reported'))
    state.record(optional, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when='call'))
    assert state.checks[known.nodeid]['status'] == 'xfailed'
    assert state.checks[optional.nodeid]['status'] == 'skipped'
    assert 'xfailed' in qualification_state.COMPLETED and 'skipped' not in qualification_state.COMPLETED


@pytest.mark.parametrize('phase,when,expected', [
    ('removable-file-integrity', 'call', True),
    ('removable-file-integrity', 'setup', False),
    ('cpu-stress', 'call', False),
])
def test_only_detected_absent_sd_can_be_an_accepted_resource_skip(tmp_path, phase, when, expected):
    state = controller(tmp_path)
    current = item('sd', phase=phase)
    state.record(current, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when=when),
                 MissingRemovableMedia('No SD card is visible to the DUT'))
    row = state.checks['sd']
    assert row['status'] == 'skipped'
    assert qualification_state.accepted(row) is expected
    if expected:
        assert row['skip_reason'] == 'No SD card is visible to the DUT'
        # A subsequent cleanup failure must still fail qualification.
        state.record(current, SimpleNamespace(start=1, stop=2, failed=True, skipped=False, when='teardown'))
        assert not qualification_state.accepted(state.checks['sd'])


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


@pytest.mark.parametrize('mismatch', ['linux', 'mcu'])
def test_each_functional_case_checks_current_candidate_and_next_case_can_recover(tmp_path, mismatch):
    from fone_testing.platforms.linux.client import LinuxIdentity
    state = controller(tmp_path)
    state.suite.expected = {'BUILD_ID': 'candidate', 'kernel': 'kernel', 'profile': 'Desktop'}
    current = LinuxIdentity('candidate', 'kernel', 'Desktop', 'aarch64', 'boot')
    wrong = LinuxIdentity('baseline', 'kernel', 'Desktop', 'aarch64', 'boot')
    state.suite.dut.linux = SimpleNamespace(identity=Mock(
        side_effect=[wrong, current] if mismatch == 'linux' else [current, current]))
    state.suite.dut.firmware = SimpleNamespace(identity=Mock(
        side_effect=[Failure('Wrong live MCU'), None] if mismatch == 'mcu' else None))
    # The old installation verdict neither proves nor vetoes the current image.
    state.prerequisites['candidate-installed'] = {'status': 'failed'}
    with pytest.raises(Failure):
        state.begin(item('first', phase='functional-features'))
    state.begin(item('second', phase='functional-features'))
    assert state.suite.dut.linux.identity.call_count == 2
    state.suite.dut.firmware.identity.assert_called_with(checkpoint='functional-second')
