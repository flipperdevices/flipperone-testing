"""Linux initialization tests for audio."""
import allure
import pytest
from tests.product.linux_assertions import require, require_i2c


pytestmark = [pytest.mark.fo_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


class TestAudioInitialization:
    @allure.epic('Media Box')
    @allure.feature('Audio initialization')
    @pytest.mark.fo_metadata(
        component='Audio', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='High',
    )
    @allure.title('Verify analog audio drivers and ALSA nodes')
    def test_analog_audio_initialized(self, devices, reporting):
        require_i2c(devices, 'nuvoton,nau8822', 'nau8822', reporting=reporting)
        card = require(devices['sound'], 'On-board analog audio', id='NAU8822', driver='asoc-simple-card', reporting=reporting)
        assert card['control'], f'NAU8822 ALSA control node missing: {card}'
        assert card['playback'], f'NAU8822 playback PCM missing: {card}'
        assert card['capture'], f'NAU8822 capture PCM missing: {card}'

    @allure.epic('Media Box')
    @allure.feature('Audio initialization')
    @pytest.mark.fo_metadata(
        component='Audio', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='High',
    )
    @pytest.mark.parametrize('card_id', ['HDMI', 'DP0'], ids=['hdmi', 'displayport'])
    @allure.title('Digital audio initialization: {card_id}')
    def test_digital_audio_initialized(self, devices, card_id, reporting):
        card = require(devices['sound'], f'{card_id} audio', id=card_id, driver='asoc-simple-card', reporting=reporting)
        assert card['control'] and card['playback'], f'ALSA nodes missing: {card}'
