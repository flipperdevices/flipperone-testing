"""Product checks for system."""
import allure
import pytest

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
    def test_dut_usb_returns_after_reboot(self, reporting, dut):
        before = dut.linux.identity('before-usb-reboot')
        after = dut.boot.reboot(before.as_dict(), before.boot_id)
        with reporting.step('Verify this USB scenario completed its own Linux reboot'):
            assert after.boot_id != before.boot_id, 'USB recovery requires a completed fresh reboot'
        dut.lab.wait_usb()
