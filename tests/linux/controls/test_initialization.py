"""Linux initialization tests for controls."""
import allure
import pytest
from tests.linux.assertions import require
from tests.linux import board_expectations as board


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Device Controls')
@allure.feature('Input and indicator initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Device Controls',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
@pytest.mark.usefixtures('engineering_board')
class TestControlsInitialization:
    @pytest.mark.parametrize('name,expected_driver', board.INPUT_DEVICES,
                             ids=['buttons', 'touchpad', 'headset-detection', 'software-buttons', 'haptic', 'power-key'])
    @allure.title('Input device initialization: {name}')
    @pytest.mark.fone_identity('c0475cddf168c37f1ceb34cbab1adbb3', testops_id=14946,
        legacy_full_name='tests.product.controls.test_initialization.TestControlsInitialization#test_input_device_initialized')
    def test_input_device_initialized(self, devices, name, expected_driver, reporting):
        if name == board.HEADSET_JACK:
            # ASoC exposes the jack under the sound card. Its driver binds to the MCU cell.
            require(devices['mcu_functions'], 'headset MCU function', name=expected_driver,
                    driver=expected_driver, reporting=reporting)
            device = require(devices['input'], 'headset jack', name=name, reporting=reporting)
        else:
            device = require(devices['input'], f'input device {name}', name=name, driver=expected_driver,
                             reporting=reporting)
        with reporting.step(f'Verify {name} has an evdev character device'):
            assert device['events'], f'No evdev character device for {name}: {device}'

    @pytest.mark.parametrize('name', board.RGB_LEDS)
    @allure.title('RGB LED initialization: {name}')
    @pytest.mark.fone_identity('bee674121d2c651d2d4330d40e849bfe', testops_id=14950,
        legacy_full_name='tests.product.controls.test_initialization.TestControlsInitialization#test_rgb_led_initialized')
    def test_rgb_led_initialized(self, devices, name, reporting):
        led = require(devices['leds'], f'{name} RGB LED', name=f'flipper-one:rgb:{name}', driver='flipper-one-leds', reporting=reporting)
        with reporting.step(f'Verify the {name} LED has red, green and blue channels'):
            assert set(led['colors']) == {'red', 'green', 'blue'}, led

    @pytest.mark.parametrize('name', board.STATUS_LEDS)
    @allure.title('Status LED initialization: {name}')
    @pytest.mark.fone_identity('a67ae0fdc737b5509b93d5c624bc2656', testops_id=15190,
        legacy_full_name='tests.product.controls.test_initialization.TestControlsInitialization#test_status_led_initialized')
    def test_status_led_initialized(self, devices, name, reporting):
        require(devices['leds'], f'yellow {name} LED', name=f'yellow:{name}', driver='leds-gpio', reporting=reporting)
