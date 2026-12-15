"""Observable Slint panel and app manager behavior, with no prior-case state."""
from fone_testing.sdk import Dut

import allure
import pytest

from tests.assertions import assert_helper_completed
from tests import known_issues
from fone_testing.reporting.journal import replay_journal


pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.fone_metadata(
    test_type='Functional',
    component='FlipCTL', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux',), interfaces=('CLI', 'HTTP'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High')]


@allure.epic('Applications')
@allure.feature('FlipCTL readiness')
@allure.title('Verify the active FlipCTL event loop answers desktop IPC')
@pytest.mark.fone_identity('db5fbfc0e9a9da4fee1305688d541349', testops_id=16374,
    legacy_full_name='tests.product.applications.test_flipctl#test_flipctl_ipc')
def test_flipctl_ipc(dut: Dut, reporting, verify_selected_candidate):
    verify_selected_candidate()
    result = dut.flipctl.ping()
    with reporting.step('Verify the running service processed the IPC ping'):
        assert result.reply == 'ok flipctl' and result.service_active == 'active', result


@allure.epic('Applications')
@allure.feature('FlipCTL remote display')
@allure.title('Verify the remote panel serves a complete rendered grayscale frame')
@pytest.mark.fone_identity('2f1d18bd36116d90d599c9328bd09bf1', testops_id=16375,
    legacy_full_name='tests.product.applications.test_flipctl#test_flipctl_remote_frame')
def test_flipctl_remote_frame(dut: Dut, reporting, verify_selected_candidate):
    verify_selected_candidate()
    frame = dut.flipctl.frame()
    with reporting.step('Verify the frame contains the full panel and visible content'):
        assert (frame.x, frame.y, frame.width, frame.height, frame.bytes) == (0, 0, 256, 144, 36864), frame
        assert frame.distinct_greys >= 2, 'Panel returned a uniform blank frame'


@allure.epic('Applications')
@allure.feature('FlipCTL app manager')
@allure.title('Discover and uninstall a user app without executing it or deleting adjacent data')
@pytest.mark.fone_identity('e65feced7260bf3ac1ea57a683085fb6', testops_id=16371,
    legacy_full_name='tests.product.applications.test_flipctl#test_app_manager_discover_and_remove')
def test_app_manager_discover_and_remove(run_application, reporting, verify_selected_candidate):
    verify_selected_candidate()
    reply = run_application('apps-remove')
    result = assert_helper_completed(reply, reporting)
    with reporting.step('Verify user-app discovery, removal and isolation'):
        assert len(result['discovered']) == 1, result
        assert result['discovered'][0]['name'] == 'QA discovery fixture', result
        assert result['discovered'][0]['shipped'] is False, result
        assert result['remove']['ok'] is True, result
        assert not result['listed_after'], result
        assert result['file_removed'] and result['data_removed'] and result['cache_removed'], result
        assert result['neighbor_preserved'] and not result['executed_during_discovery'], result


@allure.epic('Applications')
@allure.feature('FlipCTL app manager')
@allure.title('Reject run and uninstall requests for an unknown app without changing installed apps')
@pytest.mark.fone_identity('bb13e0912f0a8e5c6a8290c578e9df96', testops_id=16369,
    legacy_full_name='tests.product.applications.test_flipctl#test_app_manager_rejects_unknown_app')
def test_app_manager_rejects_unknown_app(run_application, reporting, verify_selected_candidate):
    verify_selected_candidate()
    reply = run_application('apps-unknown')
    result = assert_helper_completed(reply, reporting)
    with reporting.step('Verify both invalid actions fail and preserve the app inventory'):
        assert set(result['answers']) == {'run', 'remove'}, result
        assert all(answer['ok'] is False and answer['said'] == 'no such app'
                   for answer in result['answers'].values()), result
        assert result['inventory_unchanged'], result


@allure.epic('Applications')
@allure.feature('FlipCTL app manager')
@allure.title('Install the pinned Hello app, launch it, close through panel input and uninstall')
@pytest.mark.fone_identity('126a23679fa9c7932239391281f7429f', testops_id=16372,
    legacy_full_name='tests.product.applications.test_flipctl#test_app_manager_install_run_close_uninstall')
def test_app_manager_install_run_close_uninstall(run_application, reporting, verify_selected_candidate):
    verify_selected_candidate()
    reply = run_application('apps-lifecycle')
    if (reply['exit_code'] == 1 and reply.get('ok') is False
            and reply.get('error_code') == 'hello_app_close_timeout'
            and not reply.get('diagnostics', {}).get('cleanup_error')):
        replay_journal(reporting, reply.get('steps'), execution=reply.get('host_timing'))
        known_issues.expected_failure(known_issues.HELLO_CLOSE_TIMEOUT)
    result = assert_helper_completed(reply, reporting)
    with reporting.step('Verify installed bytes, a hosted process, input-driven close and complete uninstall'):
        assert result['install']['ok'] and result['launch']['ok'], result
        assert result['hosted_pids'] and result['frame']['distinct_greys'] >= 2, result
        assert result['running_uninstall_refused']['ok'] is False, result
        assert result['closed_via_input'] and result['remove']['ok'], result
        assert result['files_removed'] and result['inventory_restored'], result
        assert result['isolated_instance_stopped'], result
