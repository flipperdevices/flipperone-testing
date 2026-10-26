"""Linux initialization tests for storage."""
import allure
import pytest


pytestmark = [pytest.mark.fo_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


class TestStorageInitialization:
    @allure.epic('Platform')
    @allure.feature('UFS initialization')
    @pytest.mark.fo_metadata(
        component='Storage', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Storage'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @allure.title('Verify the UFS controller and logical units')
    def test_ufs_initialized(self, devices, reporting):
        disks = devices['ufs']
        reporting.attach_json('Observed UFS logical units', disks)
        assert disks, 'No UFS logical units registered'
        for disk in disks:
            assert disk['controller']['driver'], f'UFS controller driver not bound: {disk}'
            assert disk['state'] == 'running' and int(disk['size'] or 0) > 0 and disk['devnode'], disk
