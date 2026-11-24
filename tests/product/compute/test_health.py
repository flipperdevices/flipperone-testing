"""Product checks for compute."""
import allure
import pytest


@allure.epic('Platform')
@allure.feature('Kernel health after workloads')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Kernel',
    suite='Recovery',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestKernelHealthAfterLoad:
    @allure.title('Verify Linux kernel health after stress')
    def test_post_stress_kernel_health(self, reporting, dut):
        dut.workloads.health()


@allure.epic('Platform')
@allure.feature('Kernel health after reboot')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Kernel',
    suite='Recovery',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestKernelHealthAfterReboot:
    @allure.title('Verify Linux kernel health after reboot')
    def test_kernel_health_after_planned_reboot(self, suite, reporting, dut):
        dut.workloads.health(expected_boot_id=suite.after_reboot.boot_id)
