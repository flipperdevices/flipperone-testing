"""Read-only battery interface readiness through Linux power_supply."""
import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('Battery runtime readiness')
@allure.title('Verify Linux reports a valid battery capacity')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Battery',
    suite='Runtime',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('RC', 'Smoke', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.fone_identity('b4b1a8e304796a972becc54cf94f4a7e', testops_id=16380,
    legacy_full_name='tests.product.power.test_baseline#test_battery_status_is_available')
def test_battery_status_is_available(devices, reporting):
    batteries = [item for item in devices['power_supply'] if item['type'] == 'Battery']
    with reporting.step('Verify Linux exposes a battery power supply'):
        reporting.attach_json('Battery power supplies', batteries)
        assert batteries, 'Battery power-supply interface is missing'
    with reporting.step('Verify the battery reports a capacity of 0..100 %'):
        for battery in batteries:
            assert battery['capacity'] is not None, battery
            assert 0 <= int(battery['capacity']) <= 100, 'Invalid battery percentage'
