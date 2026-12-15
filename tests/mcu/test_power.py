"""MCU ownership of the shared power bus while Linux is stopped."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests import known_issues
from tests.linux.board_expectations import MCU_MAIN_BUS_DEVICES

USB_MUX = '0x47'


pytestmark = pytest.mark.fone_platform('mcu')


@allure.epic('Platform')
@allure.feature('MCU power bus')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Power',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='MCU Firmware',
    systems=('MCU Firmware', 'Flipper One Device'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestMcuPowerBus:
    @allure.title('Verify the MCU reaches the power devices on its main I2C bus')
    @pytest.mark.fone_identity('9264c040086656a7af7370c760ca5e8f', testops_id=15268,
        legacy_full_name='tests.product.power.test_mcu_standalone.TestMcuPowerBus#test_main_bus_devices')
    def test_main_bus_devices(self, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        found = dut.mcu.i2c_devices('main', checkpoint=checkpoint)
        with reporting.step('Verify the expander, PD controller, USB-C mux, fuel gauge and charger answered'):
            missing = {address: name for address, name in MCU_MAIN_BUS_DEVICES.items() if address not in found}
            if set(missing) == {USB_MUX}:
                # Only the mux, and nothing else, is the reported defect.
                known_issues.expected_failure(known_issues.USB_MUX_NOT_FOUND)
            assert not missing, f'MCU main I2C bus is missing {missing}; found {found}'
