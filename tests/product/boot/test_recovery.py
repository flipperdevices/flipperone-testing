"""Product checks for boot."""
import allure
import pytest
from tests.product.firmware.assertions import assert_linux_identity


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
    def test_candidate_identity_and_boot_remain_unchanged(self, suite, reporting, dut):
        after = dut.linux.identity('after-stress')
        assert_linux_identity(after, suite.expected, reporting)
        with reporting.step('Verify Linux kept the boot ID recorded before the workloads'):
            assert after.boot_id == suite.before.boot_id, 'Unexpected reboot during workloads'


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
    def test_planned_reboot_returns_candidate(self, suite, reporting, dut):
        # A failed continuity check must not let an earlier unexpected reboot count
        # as this planned reboot. Capture the current boot immediately before it.
        before_reboot = dut.linux.identity('before-reboot')
        assert_linux_identity(before_reboot, suite.expected, reporting)
        suite.after_reboot = dut.boot.reboot(suite.expected, before_reboot.boot_id)
