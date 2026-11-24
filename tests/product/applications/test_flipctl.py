"""Observable Slint panel and app manager behavior, with no prior-case state."""
import allure
import pytest

from fone_testing.domains.applications.operations import HelloAppCloseTimeout
from tests.product import known_issues


pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.fone_metadata(
    test_type='Functional',
    component='FlipCTL', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux',), interfaces=('CLI', 'HTTP'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High')]


@allure.epic('Applications')
@allure.feature('FlipCTL readiness')
@allure.title('Verify the active FlipCTL event loop answers desktop IPC')
def test_flipctl_ipc(applications, reporting):
    result = applications.observe('ipc')
    with reporting.step('Verify the running service processed the IPC ping'):
        assert result == {'reply': 'ok flipctl', 'service_active': 'active'}, result


@allure.epic('Applications')
@allure.feature('FlipCTL remote display')
@allure.title('Verify the remote panel serves a complete rendered grayscale frame')
def test_flipctl_remote_frame(applications, reporting):
    frame = applications.observe('frame')
    with reporting.step('Verify the frame contains the full panel and visible content'):
        assert (frame['width'], frame['height'], frame['bytes']) == (256, 144, 36864), frame
        assert frame['distinct_greys'] >= 2, 'Panel returned a uniform blank frame'


@allure.epic('Applications')
@allure.feature('FlipCTL app manager')
@allure.title('Discover and uninstall a user app without executing it or deleting adjacent data')
def test_app_manager_discover_and_remove(applications, reporting):
    result = applications.observe('apps-remove')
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
def test_app_manager_rejects_unknown_app(applications, reporting):
    result = applications.observe('apps-unknown')
    with reporting.step('Verify both invalid actions fail and preserve the app inventory'):
        assert all(answer['ok'] is False and answer['said'] == 'no such app'
                   for answer in result['answers'].values()), result
        assert result['inventory_unchanged'], result


@allure.epic('Applications')
@allure.feature('FlipCTL app manager')
@allure.title('Install the pinned Hello app, launch it, close through panel input and uninstall')
def test_app_manager_install_run_close_uninstall(applications, reporting):
    try:
        result = applications.observe('apps-lifecycle')
    except HelloAppCloseTimeout:
        known_issues.expected_failure(known_issues.HELLO_CLOSE_TIMEOUT)
    with reporting.step('Verify installed bytes, a hosted process, input-driven close and complete uninstall'):
        assert result['install']['ok'] and result['launch']['ok'], result
        assert result['hosted_pids'] and result['frame']['distinct_greys'] >= 2, result
        assert result['running_uninstall_refused']['ok'] is False, result
        assert result['closed_via_input'] and result['remove']['ok'], result
        assert result['files_removed'] and result['inventory_restored'], result
        assert result['isolated_instance_stopped'], result
