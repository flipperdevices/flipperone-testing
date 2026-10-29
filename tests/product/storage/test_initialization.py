"""Linux initialization tests for storage."""
import allure
import pytest


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('UFS initialization')
@pytest.mark.fone_metadata(
    component='Storage',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Storage'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestStorageInitialization:
    @allure.title('Verify the UFS controller and logical units')
    def test_ufs_initialized(self, devices, reporting):
        disks = devices['ufs']
        reporting.attach_json('Observed UFS logical units', disks)
        assert disks, 'No UFS logical units registered'
        for disk in disks:
            assert disk['controller']['driver'], f'UFS controller driver not bound: {disk}'
            assert disk['state'] == 'running' and int(disk['size'] or 0) > 0 and disk['devnode'], disk

    @allure.title('Verify the UFS device reports normal health')
    def test_ufs_health_is_normal(self, devices, reporting):
        health = devices['ufs_health']
        reporting.attach_json('UFS device health', health)
        assert health, 'UFS controller not found'
        assert health['manufacturer'] and health['product'], f'UFS string descriptors unreadable: {health}'
        assert int(health['raw_device_capacity'] or '0', 16) > 0, f'UFS capacity unreadable: {health}'
        assert health['pre_eol_info'] == '0x01', f'UFS pre-EOL state {health["pre_eol_info"]} (0x01 = normal)'
        for estimate in ('life_time_estimation_a', 'life_time_estimation_b'):
            # 0x01..0x0A count used rated life in 10% steps; 0x0B means the life is exceeded.
            assert 0x01 <= int(health[estimate] or '0', 16) <= 0x0A, f'UFS {estimate} {health[estimate]}'
