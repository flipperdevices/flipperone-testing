"""Product checks for compute."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.linux.workloads.assertions import completed, require_baseline
from tests.linux.boot.assertions import completed_reboot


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
    @pytest.mark.fone_identity('7b5f7fa9199808dcb8f6d2d4e2c4614e', testops_id=14941,
        legacy_full_name='tests.product.compute.test_health.TestKernelHealthAfterLoad#test_post_stress_kernel_health')
    def test_post_stress_kernel_health(self, linux_before_workloads, reporting, dut: Dut):
        with reporting.step('Require the Linux identity recorded before workloads'):
            assert linux_before_workloads is not None, 'No Linux identity recorded before workloads'
        completed(dut.linux.workloads.health(expected_boot_id=linux_before_workloads.boot_id), reporting)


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
    @pytest.mark.fone_identity('16b7122186bfa1ad8ca54d4272d2751f', testops_id=14943,
        legacy_full_name='tests.product.compute.test_health.TestKernelHealthAfterReboot#test_kernel_health_after_planned_reboot')
    def test_kernel_health_after_planned_reboot(self, workload_baseline, planned_reboot, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        after = completed_reboot(planned_reboot, reporting)
        completed(dut.linux.workloads.health(expected_boot_id=after.boot_id), reporting)
