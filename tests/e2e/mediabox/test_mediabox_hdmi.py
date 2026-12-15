"""Physical MediaBox boot and playback smoke on an analyzer-equipped lease."""
from fone_testing.sdk import Dut, Profile, Lab
from itertools import groupby
from pathlib import Path

import allure
import pytest

from tests.linux.profiles.assertions import restored as verify_restored
from tests.e2e.mediabox.playback import KodiPlayback, wait_for_picture


def paused_crc(samples):
    # A pause indicator can disappear during the sampling window.
    stable = [crc for crc, run in groupby(samples) if crc and len(list(run)) >= 3]
    assert stable, f'HDMI picture did not settle on pause: {samples}'
    return stable[-1]


def verify_picture(picture):
    assert picture and picture['signal'], picture
    assert picture['timing'].startswith('<1920x1080.p.60Hz.') and picture['crc'] > 0, picture


def sample(analyzer, evidence, phase):
    observed = analyzer.sample()
    evidence[phase] = observed
    assert observed['sync_losses'] == 0 and len(observed['samples']) >= 3, observed
    for picture in observed['samples']:
        verify_picture(picture)
    return [picture['crc'] for picture in observed['samples']]


def exercise(playback, analyzer, evidence):
    with playback.step('Wait for Kodi Home and verify a picture at 1080p60'):
        playback.kodi('menu')
        evidence['menu'] = wait_for_picture(analyzer)
        verify_picture(evidence['menu'])
    try:
        with playback.step('Play the local H.264 clip and verify changing HDMI CRC'):
            playing = playback.kodi('play')
            samples = sample(analyzer, evidence, 'play')
            assert len(set(samples)) >= 2, 'HDMI CRC did not change during play'
        with playback.step('Pause playback and verify a stable HDMI frame and playback position'):
            paused = playback.kodi('pause')
            samples = sample(analyzer, evidence, 'pause')
            evidence['paused_crc'] = paused_crc(samples)
            held = playback.kodi('state')
            assert paused['speed'] == held['speed'] == 0, (paused, held)
            assert paused['position'] > playing['position'], (playing, paused)
            assert abs(held['position'] - paused['position']) <= .25, (paused, held)
        with playback.step('Resume playback and verify changing HDMI CRC and advancing playback'):
            playback.kodi('resume')
            samples = sample(analyzer, evidence, 'resume')
            assert len(set(samples)) >= 2, 'HDMI CRC did not change during resume'
            resumed = playback.kodi('state')
            assert resumed['speed'] == 1 and resumed['position'] > held['position'], (held, resumed)
    finally:
        playback.kodi('stop')
    with playback.step('Verify the Kodi menu returned after playback stopped'):
        evidence['menu_after_stop'] = wait_for_picture(analyzer)
        verify_picture(evidence['menu_after_stop'])


@allure.epic('Applications')
@allure.feature('MediaBox HDMI playback')
@allure.title('Boot MediaBox at 1080p60 and observe HDMI CRC through play, pause and resume')
@pytest.mark.fone_platform('linux')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='MediaBox', suite='Applications', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux', 'HDMI Display'), interfaces=('HDMI', 'UART'),
    release_lanes=('RC', 'Regression', 'Nightly'), criticality='High')
@pytest.mark.fone_identity('c6ee22b408bbc6f91e491a1b73f0b6b8', testops_id=17133,
    legacy_full_name='tests.product.display.test_mediabox_hdmi#test_mediabox_hdmi_smoke')
def test_mediabox_hdmi_smoke(dut: Dut, lab: Lab, profile_session, reporting, verify_selected_candidate):
    verify_selected_candidate()
    playback = KodiPlayback(dut.linux.helpers, reporting)
    evidence = {}
    try:
        with lab.hdmi_analyzer() as analyzer:
            with reporting.step('Configure the leased analyzer EDID for 1080p60'):
                analyzer.select_1080p()
            with profile_session(Profile.MEDIA_BOX, media_smoke=True) as profile:
                clip = Path(__file__).with_name('fixtures') / 'mediabox-smoke.mp4'
                clone = profile.create(media_clip=clip)
                booted = profile.boot(clone['name'], clone['subvolume'])
                with reporting.step('Verify the booted MediaBox matches the original Linux build'):
                    assert booted['profile']['release'].get('BUILD_ID') == profile.original['media_build'], booted
                exercise(playback, analyzer, evidence)
            verify_restored(profile.restored, profile.original, reporting=reporting)
    finally:
        reporting.attach_json('MediaBox HDMI samples', evidence)
