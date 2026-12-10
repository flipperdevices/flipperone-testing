"""Linux initialization tests for storage."""
import allure
import pytest


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Platform')
@allure.feature('UFS initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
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
    @allure.title('Verify UFS logical units and device health')
    @pytest.mark.fone_identity('4526d943a3f4a8ba424e8d5ae3405f6e', testops_id=14949,
        legacy_full_name='tests.product.storage.test_initialization.TestStorageInitialization#test_ufs_initialized')
    def test_ufs_initialized(self, devices, reporting):
        disks = devices['ufs']
        with reporting.step('Verify every UFS logical unit is running, sized and bound to its controller driver'):
            reporting.attach_json('Observed UFS logical units', disks)
            assert disks, 'No UFS logical units registered'
            for disk in disks:
                assert disk['controller']['driver'], f'UFS controller driver not bound: {disk}'
                assert disk['state'] == 'running' and int(disk['size'] or 0) > 0 and disk['devnode'], disk

        health = devices['ufs_health']
        with reporting.step('Verify the UFS device descriptors and capacity are readable'):
            reporting.attach_json('UFS device health', health)
            assert health, 'UFS controller not found'
            assert health['manufacturer'] and health['product'], f'UFS string descriptors unreadable: {health}'
            assert int(health['raw_device_capacity'] or '0', 16) > 0, f'UFS capacity unreadable: {health}'
        with reporting.step('Verify UFS wear: normal pre-EOL state and lifetime estimates within the rated life'):
            assert health['pre_eol_info'] == '0x01', f'UFS pre-EOL state {health["pre_eol_info"]} (0x01 = normal)'
            for estimate in ('life_time_estimation_a', 'life_time_estimation_b'):
                # 0x01..0x0A count used rated life in 10% steps; 0x0B means the life is exceeded.
                assert 0x01 <= int(health[estimate] or '0', 16) <= 0x0A, f'UFS {estimate} {health[estimate]}'
