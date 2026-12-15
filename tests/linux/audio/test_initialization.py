"""Linux initialization tests for audio."""
import allure
import pytest
from tests.linux.assertions import require, require_i2c


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Media Box')
@allure.feature('Audio initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Audio',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestAudioInitialization:
    @allure.title('Verify analog audio drivers and ALSA nodes')
    @pytest.mark.fone_identity('437c8997fdf7def81a301922306ef569', testops_id=14933,
        legacy_full_name='tests.product.audio.test_initialization.TestAudioInitialization#test_analog_audio_initialized')
    def test_analog_audio_initialized(self, devices, reporting):
        require_i2c(devices, 'nuvoton,nau8822', 'nau8822', reporting=reporting)
        card = require(devices['sound'], 'On-board analog audio', id='NAU8822', driver='asoc-simple-card', reporting=reporting)
        with reporting.step('Verify the NAU8822 card exposes ALSA control, playback and capture nodes'):
            assert card['control'], f'NAU8822 ALSA control node missing: {card}'
            assert card['playback'], f'NAU8822 playback PCM missing: {card}'
            assert card['capture'], f'NAU8822 capture PCM missing: {card}'

    @pytest.mark.parametrize('card_id', ['HDMI', 'DP0'], ids=['hdmi', 'displayport'])
    @allure.title('Digital audio initialization: {card_id}')
    @pytest.mark.fone_identity('713e6f514cd8b2607012ff91890ddac6', testops_id=14919,
        legacy_full_name='tests.product.audio.test_initialization.TestAudioInitialization#test_digital_audio_initialized')
    def test_digital_audio_initialized(self, devices, card_id, reporting):
        card = require(devices['sound'], f'{card_id} audio', id=card_id, driver='asoc-simple-card', reporting=reporting)
        with reporting.step(f'Verify the {card_id} card exposes ALSA control and playback nodes'):
            assert card['control'] and card['playback'], f'ALSA nodes missing: {card}'
