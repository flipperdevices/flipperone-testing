"""Linux initialization tests for power."""
import allure
import pytest
from tests.linux.assertions import require, require_number
from tests.linux import board_expectations as board


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('Power management initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Power',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.usefixtures('engineering_board')
class TestPowerInitialization:
    @pytest.mark.parametrize('name,compatible,expected_driver', board.POWER_ICS,
                             ids=['pmic', 'charger', 'fuel-gauge', 'gpio-expander', 'ina4230-40', 'ina4230-41',
                                  'ina4230-43', 'ina4230-44', 'ina4230-46', 'ina219-45'])
    @allure.title('Power IC initialization: {compatible} at {name}')
    @pytest.mark.fone_identity('c59aa5085754c98d66c90b981cc4dda9', testops_id=15187,
        legacy_full_name='tests.product.power.test_initialization.TestPowerInitialization#test_power_ic_initialized')
    def test_power_ic_initialized(self, devices, name, compatible, expected_driver, reporting):
        device = require(devices['i2c'], f'power IC at {name}', name=name, driver=expected_driver,
                         reporting=reporting)
        with reporting.step(f'Verify the device at {name} is {compatible}'):
            assert compatible in device['compatible'], f'{name} is not {compatible}: {device}'

    @pytest.mark.parametrize('name,kind,expected_driver', board.POWER_SUPPLIES,
                             ids=['battery', 'charger', 'usb-pd'])
    @allure.title('Power supply initialization: {name}')
    @pytest.mark.fone_identity('7d5c495983af51fd0727a833e3ecacf9', testops_id=15189,
        legacy_full_name='tests.product.power.test_initialization.TestPowerInitialization#test_power_supply_initialized')
    def test_power_supply_initialized(self, devices, name, kind, expected_driver, reporting):
        require(devices['power_supply'], f'power supply {name}', name=name, type=kind, driver=expected_driver,
                reporting=reporting)

    @allure.title('Verify the battery reports a healthy state')
    @pytest.mark.fone_metadata(component='Battery')
    @pytest.mark.fone_identity('389c57fc3bfca013f711bf20b4721bcd', testops_id=15192,
        legacy_full_name='tests.product.power.test_initialization.TestPowerInitialization#test_battery_reports_healthy_state')
    def test_battery_reports_healthy_state(self, devices, reporting):
        battery = require(devices['power_supply'], 'Battery gauge', name=board.BATTERY_NAME, reporting=reporting)
        with reporting.step('Verify the battery is present and reports good health'):
            assert battery['present'] == '1' and battery['health'] == 'Good', battery
        with reporting.step(f'Verify the battery voltage is within {board.BATTERY_MV[0]}..{board.BATTERY_MV[1]} mV'):
            millivolts = require_number(battery, 'voltage_now', integer=True) // 1000
            assert board.BATTERY_MV[0] <= millivolts <= board.BATTERY_MV[1], f'Battery voltage {millivolts} mV outside {board.BATTERY_MV}'
        with reporting.step(f'Verify the battery temperature is within {board.BATTERY_C[0]}..{board.BATTERY_C[1]} C'):
            celsius = require_number(battery, 'temp', integer=True) / 10
            assert board.BATTERY_C[0] <= celsius <= board.BATTERY_C[1], f'Battery temperature {celsius} C outside {board.BATTERY_C}'
