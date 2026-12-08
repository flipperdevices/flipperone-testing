"""Product checks for boot."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.product.firmware.assertions import assert_linux_identity
from tests.product.boot.assertions import completed_reboot
from tests.product.boot.actions import reboot_linux
from tests.workload_fixtures import PlannedReboot


@allure.epic('Boot & Profiles')
@allure.feature('Linux boot continuity')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Boot',
    suite='Stability',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestLinuxBootContinuity:
    @allure.title('Verify Linux identity and boot continuity after stress')
    def test_candidate_identity_and_boot_remain_unchanged(
            self, linux_before_workloads, expected_linux_identity, reporting, dut: Dut):
        after = dut.linux.identity('after-stress')
        assert_linux_identity(after, expected_linux_identity, reporting)
        with reporting.step('Verify Linux kept the boot ID recorded before the workloads'):
            assert linux_before_workloads is not None, 'No Linux identity recorded before workloads'
            assert after.boot_id == linux_before_workloads.boot_id, 'Unexpected reboot during workloads'


@allure.epic('Boot & Profiles')
@allure.feature('Linux reboot recovery')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Boot',
    suite='Recovery',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware', 'Storage'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestLinuxRebootRecovery:
    @allure.title('Verify the candidate returns after a planned reboot')
    def test_planned_reboot_returns_candidate(self, workload_observations, dut: Dut, expected_linux_identity, reporting):
        observed = workload_observations.reboot = PlannedReboot()
        try:
            observed.before = dut.linux.identity('before-reboot')
            assert_linux_identity(observed.before, expected_linux_identity, reporting)
            observed.after = reboot_linux(dut.linux, observed.before.boot_id, reporting)
        except Exception as error:
            observed.error = str(error)
            raise
        after = completed_reboot(observed, reporting)
        assert_linux_identity(after, expected_linux_identity, reporting)
