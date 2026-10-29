"""Linux initialization tests for firmware."""
import allure
import pytest
from tests.product.linux_assertions import require, require_i2c


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Linux MCU driver initialization')
@pytest.mark.fone_metadata(
    component='MCU',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestFirmwareInitialization:
    @allure.title('Verify the Linux MCU driver is initialized')
    def test_mcu_initialized(self, devices, reporting):
        require_i2c(devices, 'flipper,one-mcu', 'flipper-one-mcu', reporting=reporting)

    # Power, regulators and thermal are registered by the MFD driver but have no Linux driver yet.
    @pytest.mark.parametrize('name,expected_driver', [
        ('flipper-one-haptic', 'flipper-one-haptic'),
        ('flipper-one-input', 'flipper-one-input'),
        ('flipper-one-leds', 'flipper-one-leds'),
        ('flipper-one-typec', 'flipper-one-typec'),
        ('flipper-one-power', None),
        ('flipper-one-regulators', None),
        ('flipper-one-thermal', None),
    ], ids=['haptic', 'input', 'leds', 'typec', 'power', 'regulators', 'thermal'])
    @allure.title('MCU function initialization: {name}')
    def test_mcu_function_initialized(self, devices, name, expected_driver, reporting):
        function = require(devices['mcu_functions'], name, name=name, reporting=reporting)
        if expected_driver:
            assert function['driver'] == expected_driver, f'{name} is not bound to {expected_driver}: {function}'
