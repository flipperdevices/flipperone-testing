"""Product verdicts remain independent after successful candidate preparation."""
from contextlib import contextmanager
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from fone_testing.execution import qualification_state
from fone_testing.execution.qualification_state import NightlyState
from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.pytest_plugin.resource_skips import UnavailableResource


def item(name='feature', runtime='linux', phase='smoke-and-tools', optional=()):
    marks = {
        'nightly_phase': SimpleNamespace(args=(phase,)),
    }
    if runtime:
        marks['fone_runtime'] = SimpleNamespace(args=(runtime,))
    return SimpleNamespace(nodeid=name, originalname=name,
        get_closest_marker=marks.get,
        iter_markers=lambda kind: ([SimpleNamespace(args=(resource,)) for resource in optional]
                                  if kind == 'fone_optional_resource' else [marks[kind]] if kind in marks else []))


def controller(tmp_path):
    @contextmanager
    def phase(name):
        yield
    suite = SimpleNamespace(phase=phase, results=[], plan={},
        resources=SimpleNamespace(output=tmp_path, deadline=time.time() + 60, network={'address': '192.0.2.10'}),
        lab=SimpleNamespace(switch_runtime=Mock()))
    return NightlyState(suite)


def test_later_case_retries_failed_runtime_acquisition(tmp_path):
    state = controller(tmp_path)
    state.suite.resources.network = None
    def ready(runtime):
        if state.suite.lab.switch_runtime.call_count == 1:
            raise Failure('Temporary lease readiness failure')
        state.suite.resources.network = {'address': '192.0.2.11'}
    state.suite.lab.switch_runtime.side_effect = ready
    with pytest.raises(Failure, match='Current case could not acquire linux runtime'):
        state.begin(item('first'))
    state.begin(item('second'))
    assert state.suite.lab.switch_runtime.call_count == 2
    assert 'second' not in state.blocked_cases


def test_standalone_requires_verified_cpu_off_state(tmp_path):
    state = controller(tmp_path)
    def ready(runtime):
        assert runtime == 'mcu-standalone'
        state.suite.resources.network = None
        state.suite.resources.runtime_state = 'mcu-standalone'
    state.suite.lab.switch_runtime.side_effect = ready
    state.begin(item('first', runtime='mcu-standalone'))
    state.begin(item('second', runtime='mcu-standalone'))
    state.suite.lab.switch_runtime.assert_called_once_with('mcu-standalone')


def test_connection_loss_invalidates_address_and_next_case_reacquires(tmp_path):
    state = controller(tmp_path)
    current = item('transport')
    state.record(current, SimpleNamespace(start=1, stop=2, failed=True, skipped=False, when='call'),
                 ConnectionLost('Temporary SSH disconnect'))
    assert state.suite.resources.network is None
    state.begin(item('next'))
    state.suite.lab.switch_runtime.assert_called_once_with('linux')


def test_expected_failure_completes_its_check_and_a_plain_skip_does_not(tmp_path):
    state = controller(tmp_path)
    known, optional = item('known-defect'), item('optional')
    state.record(known, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when='call',
                                        wasxfail='flipperone-project#82: reported'))
    state.record(optional, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when='call'))
    assert state.checks[known.nodeid]['status'] == 'xfailed'
    assert state.checks[optional.nodeid]['status'] == 'skipped'
    assert 'xfailed' in qualification_state.COMPLETED and 'skipped' not in qualification_state.COMPLETED


@pytest.mark.parametrize('phase,when,optional,expected', [
    ('arbitrary-phase', 'call', ('SD card',), True),
    ('arbitrary-phase', 'setup', ('SD card',), False),
    ('another-phase', 'call', (), False),
])
def test_only_detected_absent_sd_can_be_an_accepted_resource_skip(tmp_path, phase, when, optional, expected):
    state = controller(tmp_path)
    current = item('sd', phase=phase, optional=optional)
    state.record(current, SimpleNamespace(start=1, stop=2, failed=False, skipped=True, when=when),
                 UnavailableResource('SD card', 'No SD card is visible to the DUT'))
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
    state.suite.resources.deadline = 0
    with pytest.raises(pytest.fail.Exception, match='Overall qualification deadline reached'):
        state.begin(item())
    state.suite.lab.switch_runtime.assert_not_called()


@pytest.mark.parametrize('runtime', ['mcu', None])
def test_checks_without_linux_transport_remain_independent_of_linux_readiness(tmp_path, runtime):
    state = controller(tmp_path)
    state.suite.resources.network = None
    state.suite.lab.switch_runtime.side_effect = Failure('Linux cannot boot')
    state.begin(item('independent', runtime=runtime))
    state.suite.lab.switch_runtime.assert_not_called()


@pytest.mark.parametrize('mismatch', ['linux', 'mcu'])
def test_each_functional_case_checks_current_candidate_and_next_case_can_recover(tmp_path, mismatch):
    from contextlib import nullcontext
    from tests.device_fixtures import verify_candidate_pair
    from fone_testing.platforms.linux.client import LinuxIdentity
    state = controller(tmp_path)
    suite = state.suite
    suite.expected = {'BUILD_ID': 'candidate', 'kernel': 'kernel', 'profile': 'Desktop'}
    expected_mcu = {'rp2350_firmware_commit': 'abcdef12', 'rp2350_firmware_commit_dirty': 'false',
                    'rp2350_firmware_target': '2', 'rp2350_hardware_uid': '1234567890abcdef'}
    suite.candidate = {'mcu': {'expect': expected_mcu}}
    suite.initial = {'report': {'versions': {'mcu': expected_mcu}}}
    suite.dut = SimpleNamespace()
    current = LinuxIdentity('candidate', 'kernel', 'Desktop', 'aarch64', 'boot')
    wrong = LinuxIdentity('baseline', 'kernel', 'Desktop', 'aarch64', 'boot')
    suite.dut.linux = SimpleNamespace(identity=Mock(
        side_effect=[wrong, current] if mismatch == 'linux' else [current, current]))
    suite.dut.mcu = SimpleNamespace(identity=Mock(side_effect=[{**expected_mcu,
        'rp2350_firmware_commit': 'badcafe'}, expected_mcu] if mismatch == 'mcu' else None,
        return_value=expected_mcu))
    report = SimpleNamespace(step=lambda _: nullcontext(), attach_json=Mock())
    state.begin(item('first', phase='functional-features'))
    with pytest.raises(AssertionError):
        verify_candidate_pair(suite, 'functional-first', report)
    state.begin(item('second', phase='functional-features'))
    verify_candidate_pair(suite, 'functional-second', report)
    assert suite.dut.linux.identity.call_count == 2
