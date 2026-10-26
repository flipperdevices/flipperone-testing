"""Read-only CPU and RAM readiness on the running Linux image."""
import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('CPU runtime readiness')
@allure.title('Verify Linux exposes CPU topology and online processors')
@pytest.mark.fone_metadata(
    component='CPU',
    suite='Runtime',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('Smoke', 'Regression'),
    criticality='Core',
)
def test_cpu_topology_is_available(devices, reporting):
    observed = devices['cpu']
    reporting.attach_json('CPU topology', observed)
    assert observed, 'Linux exposes no processors'
    assert any(cpu['online'] for cpu in observed), 'No online processor'
    assert len({cpu['name'] for cpu in observed}) == len(observed), 'Duplicate processor identity'


@allure.epic('Platform')
@allure.feature('RAM runtime readiness')
@allure.title('Verify Linux exposes consistent total and available RAM')
@pytest.mark.fone_metadata(
    component='RAM',
    suite='Runtime',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('Smoke', 'Regression'),
    criticality='Core',
)
def test_ram_accounting_is_available(devices, reporting):
    observed = devices['meminfo']
    reporting.attach_json('Memory accounting', observed)
    total, total_unit = observed['MemTotal'].split()
    available, available_unit = observed['MemAvailable'].split()
    assert total_unit == available_unit == 'kB', 'Unexpected memory accounting units'
    assert int(total) > 0 and 0 <= int(available) <= int(total), 'Invalid RAM accounting'
