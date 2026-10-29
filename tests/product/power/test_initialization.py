"""Linux initialization tests for power."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]

# Rail monitors are fitted on engineering boards, which is every lab DUT.
POWER_ICS = [
    ('1-0023', 'rockchip,rk806', 'rk8xx-i2c'),
    ('2-006b', 'ti,bq25798', 'bq257xx'),
    ('2-0055', 'ti,bq28z620', 'bq27xxx-battery'),
    ('2-0020', 'nxp,pcal6416', 'pca953x'),
    ('2-0040', 'ti,ina4230', 'ina4230'),
    ('2-0041', 'ti,ina4230', 'ina4230'),
    ('2-0043', 'ti,ina4230', 'ina4230'),
    ('2-0044', 'ti,ina4230', 'ina4230'),
    ('2-0046', 'ti,ina4230', 'ina4230'),
    ('2-0045', 'ti,ina219', 'ina2xx'),
]
BATTERY_MV = (6000, 8800)
BATTERY_C = (0, 60)


@allure.epic('Platform')
@allure.feature('Power management initialization')
@pytest.mark.fone_metadata(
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
class TestPowerInitialization:
    @pytest.mark.parametrize('name,compatible,expected_driver', POWER_ICS,
                             ids=['pmic', 'charger', 'fuel-gauge', 'gpio-expander', 'ina4230-40', 'ina4230-41',
                                  'ina4230-43', 'ina4230-44', 'ina4230-46', 'ina219-45'])
    @allure.title('Power IC initialization: {compatible} at {name}')
    def test_power_ic_initialized(self, devices, name, compatible, expected_driver, reporting):
        device = require(devices['i2c'], compatible, name=name, driver=expected_driver, reporting=reporting)
        assert compatible in device['compatible'], f'{name} is not {compatible}: {device}'

    @pytest.mark.parametrize('name,kind,expected_driver', [
        ('bq28z620-0', 'Battery', 'bq27xxx-battery'),
        ('bq257xx-charger', 'USB', 'bq257xx-charger'),
        ('tcpm-source-psy-2-0022', 'USB', 'typec_fusb302'),
    ], ids=['battery', 'charger', 'usb-pd'])
    @allure.title('Power supply initialization: {name}')
    def test_power_supply_initialized(self, devices, name, kind, expected_driver, reporting):
        require(devices['power_supply'], name, name=name, type=kind, driver=expected_driver, reporting=reporting)

    @allure.title('Verify the battery reports a healthy state')
    @pytest.mark.fone_metadata(component='Battery')
    def test_battery_reports_healthy_state(self, devices, reporting):
        battery = require(devices['power_supply'], 'Battery gauge', name='bq28z620-0', reporting=reporting)
        assert battery['present'] == '1' and battery['health'] == 'Good', battery
        millivolts, celsius = int(battery['voltage_now']) // 1000, int(battery['temp']) / 10
        assert BATTERY_MV[0] <= millivolts <= BATTERY_MV[1], f'Battery voltage {millivolts} mV outside {BATTERY_MV}'
        assert BATTERY_C[0] <= celsius <= BATTERY_C[1], f'Battery temperature {celsius} C outside {BATTERY_C}'
