"""Read-only RAM accounting on the running Linux image."""
import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('RAM runtime readiness')
@allure.title('Verify Linux exposes consistent total and available RAM')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='RAM',
    suite='Runtime',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Smoke', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.fone_identity('5b2928e65d830f83f3281e30da44041c', testops_id=16382,
    legacy_full_name='tests.product.compute.test_baseline#test_ram_accounting_is_available')
def test_ram_accounting_is_available(devices, reporting):
    observed = devices['meminfo']
    with reporting.step('Verify MemTotal and MemAvailable are reported in kB and are consistent'):
        reporting.attach_json('Memory accounting', observed)
        total, total_unit = observed['MemTotal'].split()
        available, available_unit = observed['MemAvailable'].split()
        assert total_unit == available_unit == 'kB', 'Unexpected memory accounting units'
        assert int(total) > 0 and 0 <= int(available) <= int(total), 'Invalid RAM accounting'
