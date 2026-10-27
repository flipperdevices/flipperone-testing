"""Product checks for system."""
import allure
import pytest


@allure.epic('Boot & Profiles')
@allure.feature('USB availability after reboot')
@pytest.mark.fone_metadata(
    component='USB',
    suite='Recovery',
    level='Integration',
    intent='Technical',
    primary_system='Flipper One Device',
    systems=('Flipper One Device', 'CPU Linux', 'MCU Firmware'),
    interfaces=('CLI',),
    release_lanes=('Nightly', 'Regression'),
    criticality='Core',
)
class TestUsbRecovery:
    @allure.title('Verify the DUT USB device returns after reboot')
    def test_dut_usb_returns_after_reboot(self, reporting, dut):
        dut.lab.wait_usb()
