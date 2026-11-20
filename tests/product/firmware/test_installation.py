"""Product checks for firmware."""
import allure
import pytest


@allure.epic('Boot & Profiles')
@allure.feature('Firmware candidate installation')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Firmware',
    suite='Installation',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware', 'Storage'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestCandidateInstallation:
    @allure.title('Prepare and verify the selected firmware candidate')
    def test_candidate_installation_is_verified(self, reporting, dut):
        dut.firmware.install_candidate()


@allure.epic('Boot & Profiles')
@allure.feature('MCU image write verification')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Firmware',
    suite='Installation',
    level='Component',
    intent='Technical',
    primary_system='MCU Firmware',
    systems=('MCU Firmware',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestMcuImageWrite:
    @allure.title('Verify the MCU image was written and read back')
    def test_mcu_firmware_write_is_verified(self, reporting, dut):
        dut.firmware.verify_mcu_installation()
