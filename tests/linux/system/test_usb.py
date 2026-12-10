"""Product checks for system."""
from fone_testing.sdk import Dut, Lab
from tests.linux.boot.actions import reboot_linux
import allure
import pytest
from tests.linux.firmware.assertions import assert_linux_identity

pytestmark = pytest.mark.fone_platform('linux')


@allure.epic('Boot & Profiles')
@allure.feature('USB availability after reboot')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='USB',
    suite='Recovery',
    level='Integration',
    intent='Technical',
    primary_system='Flipper One Device',
    systems=('Flipper One Device', 'CPU Linux', 'MCU Firmware'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestUsbRecovery:
    @allure.title('Verify the DUT USB device returns after reboot')
    @pytest.mark.fone_identity('27a51605e80f51ff1c089fe070f2bfa3', testops_id=14938,
        legacy_full_name='tests.product.system.test_usb.TestUsbRecovery#test_dut_usb_returns_after_reboot')
    def test_dut_usb_returns_after_reboot(self, reporting, dut: Dut, lab: Lab, expected_linux_identity):
        before = dut.linux.identity('before-usb-reboot')
        assert_linux_identity(before, expected_linux_identity, reporting)
        after = reboot_linux(dut.linux, before.boot_id, reporting)
        assert_linux_identity(after, expected_linux_identity, reporting)
        with reporting.step('Verify this USB scenario completed its own Linux reboot'):
            assert after.boot_id != before.boot_id, 'USB recovery requires a completed fresh reboot'
        enumerated = lab.wait_usb()
        with reporting.step('Verify the host enumerated the leased DUT USB device within 30 s'):
            assert enumerated.returncode == 0, 'Host USB enumeration did not return after reboot'
