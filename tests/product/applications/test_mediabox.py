"""Legacy fake-flipctl2 MediaBox; requires its backend, HDMI and user compositor."""
import allure
import pytest


pytestmark = [pytest.mark.fone_platform('linux')]


@allure.epic('Applications')
@allure.feature('MediaBox lifecycle')
@allure.title('Launch Kodi through MediaBox, observe a live process, stop it and verify exit')
@pytest.mark.fone_metadata(
    component='MediaBox', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux', 'HDMI Display'), interfaces=('HTTP', 'HDMI'),
    release_lanes=('Nightly', 'Regression'), criticality='High')
def test_mediabox_kodi_lifecycle(applications, reporting):
    result = applications.observe('mediabox')
    with reporting.step('Verify launch survives startup and stop removes the runtime'):
        assert result['launch']['success'] is True, result
        assert len(result['alive_samples']) == 3, result
        assert all(item['kodiRunning'] is True for item in result['alive_samples']), result
        assert result['stop']['success'] is True, result
        assert result['stopped']['running'] is False and result['stopped']['kodiRunning'] is False, result
