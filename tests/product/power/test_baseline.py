"""Read-only battery interface readiness through Linux power_supply."""
import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('Battery runtime readiness')
@allure.title('Verify Linux exposes battery capacity and voltage')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Battery',
    suite='Runtime',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'Regression'),
    criticality='Core',
)
def test_battery_status_is_available(devices, reporting):
    batteries = [item for item in devices['power_supply'] if item['type'] == 'Battery']
    with reporting.step('Verify Linux exposes a battery power supply'):
        reporting.attach_json('Battery power supplies', batteries)
        assert batteries, 'Battery power-supply interface is missing'
    with reporting.step('Verify the battery reports a capacity of 0..100 % and a positive voltage'):
        for battery in batteries:
            assert battery['capacity'] is not None and battery['voltage_now'] is not None, battery
            assert 0 <= int(battery['capacity']) <= 100, 'Invalid battery percentage'
            assert int(battery['voltage_now']) > 0, 'Battery voltage is not positive'
