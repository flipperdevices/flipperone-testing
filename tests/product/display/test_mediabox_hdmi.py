"""Physical MediaBox boot and playback smoke on an analyzer-equipped lease."""
from pathlib import Path

import allure
import pytest

from fone_testing.domains.applications.mediabox import MediaBoxSmoke


@allure.epic('Applications')
@allure.feature('MediaBox HDMI playback')
@allure.title('Boot MediaBox at 1080p60 and observe HDMI CRC through play, pause and resume')
@pytest.mark.fone_platform('linux')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='MediaBox', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux', 'HDMI Display'), interfaces=('HDMI', 'UART'),
    release_lanes=('RC', 'Regression', 'Nightly'), criticality='High')
def test_mediabox_hdmi_smoke(suite):
    MediaBoxSmoke(suite).run(Path(__file__).with_name('fixtures') / 'mediabox-smoke.mp4')
