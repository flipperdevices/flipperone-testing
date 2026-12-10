"""Live transactions and device control across the Linux/MCU boundary."""
from fone_testing.sdk import Dut
import allure
import pytest
from pathlib import Path

pytestmark = pytest.mark.fone_platform('linux')


@allure.epic('Device Controls')
@allure.feature('Linux and MCU interconnect')
@pytest.mark.fone_metadata(
    test_type='Functional', component='Device Controls', suite='MCU interconnect', level='Integration',
    intent='Technical', primary_system='MCU Firmware',
    systems=('CPU Linux', 'MCU Firmware'), interfaces=('I2C',),
    release_lanes=('Smoke', 'RC', 'Nightly', 'Regression'), criticality='Core',
)
class TestMcuInterconnect:
    @allure.title('Read the MCU interconnect protocol version from Linux over I2C')
    @pytest.mark.fone_identity('01a0821848cb1c47539bca7167033c81', testops_id=17098,
        legacy_full_name='tests.product.controls.test_mcu_interconnect.TestMcuInterconnect#test_linux_mcu_exchange')
    def test_linux_mcu_exchange(self, dut: Dut, checkpoint, reporting, verified_candidate_pair):
        verified_candidate_pair(checkpoint + '-exchange')
        observed = dut.linux.helpers.run(Path(__file__).with_name('interconnect_agent.py'), {'action': 'exchange'},
            label=checkpoint + '-interconnect-exchange', seconds=20, timeout=30, reserve=45, kill_after=5)
        with reporting.step('Verify the MCU replied with interconnect protocol version 1'):
            assert observed['exit_code'] == 0, observed
            assert observed['protocol_version'] == 1, observed

    @allure.title('Control an RGB LED from Linux and verify the MCU register')
    @pytest.mark.fone_identity('ceb4e184e8ab3bd5e08c79f7dce47236', testops_id=17097,
        legacy_full_name='tests.product.controls.test_mcu_interconnect.TestMcuInterconnect#test_linux_mcu_device_control')
    def test_linux_mcu_device_control(self, dut: Dut, checkpoint, reporting, verified_candidate_pair):
        verified_candidate_pair(checkpoint + '-led')
        observed = dut.linux.helpers.run(Path(__file__).with_name('interconnect_agent.py'), {'action': 'led'},
            label=checkpoint + '-interconnect-led', seconds=20, timeout=30, reserve=45, kill_after=5)
        with reporting.step('Verify both LED states reached the MCU and the original state was restored'):
            assert observed['exit_code'] == 0, observed
            assert observed['register_values'] == [0, 0xf800], observed
            assert observed['restored'] is True, observed
