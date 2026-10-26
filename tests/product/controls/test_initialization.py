"""Linux initialization tests for controls."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fo_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


class TestControlsInitialization:
    @allure.epic('Device Controls')
    @allure.feature('Input and indicator initialization')
    @pytest.mark.fo_metadata(
        component='Device Controls', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='High',
    )
    @pytest.mark.parametrize('name,expected_driver', [
        ('Flipper One Buttons', 'flipper-one-input'),
        ('Flipper One Touchpad', 'flipper-one-input'),
        ('Flipper One Headset', 'flipper-one-input'),
        ('Flipper One Software Buttons', 'flipper-one-input'),
        ('Flipper One Haptic', 'flipper-one-haptic'),
    ], ids=['buttons', 'touchpad', 'headset-detection', 'software-buttons', 'haptic'])
    @allure.title('Input device initialization: {name}')
    def test_input_device_initialized(self, devices, name, expected_driver, reporting):
        device = require(devices['input'], name, name=name, driver=expected_driver, reporting=reporting)
        assert device['events'], f'No evdev character device for {name}: {device}'

    @allure.epic('Device Controls')
    @allure.feature('Input and indicator initialization')
    @pytest.mark.fo_metadata(
        component='Device Controls', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='High',
    )
    @pytest.mark.parametrize('name', ['link', 'wifi', 'eth0', 'eth1'])
    @allure.title('RGB LED initialization: {name}')
    def test_rgb_led_initialized(self, devices, name, reporting):
        led = require(devices['leds'], f'{name} RGB LED', name=f'flipper-one:rgb:{name}', driver='flipper-one-leds', reporting=reporting)
        assert set(led['colors']) == {'red', 'green', 'blue'}, led
