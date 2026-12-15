"""TV Media Box: boot the shipped profile and watch Kodi as a service on the main display."""
from fone_testing.sdk import Dut, Profile
import allure
import pytest
from tests.assertions import assert_helper_completed
from tests.linux.profiles.assertions import (
    created as verify_created, active as verify_active, restored as verify_restored,
)


pytestmark = [pytest.mark.fone_platform('linux')]


@allure.epic('Applications')
@allure.feature('MediaBox lifecycle')
@allure.title('Boot the TV Media Box profile, observe Kodi running, stop and restart its service, then return')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='MediaBox', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux', 'HDMI Display', 'Storage'), interfaces=('CLI', 'HDMI'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High')
@pytest.mark.fone_identity('a7c395489c54b0ed3654751a8e434b04', testops_id=16373,
    legacy_full_name='tests.product.applications.test_mediabox#test_mediabox_kodi_lifecycle')
def test_mediabox_kodi_lifecycle(run_application, dut: Dut, profile_session, reporting, verify_selected_candidate):
    verify_selected_candidate()
    with profile_session(Profile.MEDIA_BOX) as scenario:
        original = scenario.original
        created = scenario.create()
        verify_created(original, created, reporting=reporting)
        booted = scenario.boot(created['name'], created['subvolume'])
        verify_active(booted, original, created, reporting=reporting)
        reply = run_application('mediabox', media_profile=scenario.request['kind'])
        result = assert_helper_completed(reply, reporting)
        with reporting.step('Verify Kodi survived startup, exited on stop and came back on start'):
            assert len(result['alive_samples']) == 3, result
            assert all(item['kodi_running'] is True and item['unit'] == 'active'
                       for item in result['alive_samples']), result
            assert result['stopped']['kodi_running'] is False and result['stopped']['unit'] != 'active', result
            assert len(result['restarted_samples']) == 3, result
            assert all(item['kodi_running'] is True and item['unit'] == 'active'
                       for item in result['restarted_samples']), result
    verify_restored(scenario.restored, original, reporting=reporting)
