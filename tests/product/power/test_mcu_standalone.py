"""MCU ownership of the shared power bus while Linux is stopped."""
import allure
import pytest
from tests.product.board_expectations import MCU_MAIN_BUS_DEVICES


pytestmark = pytest.mark.fone_platform('mcu')


@allure.epic('Platform')
@allure.feature('MCU power bus')
@pytest.mark.fone_metadata(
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
    def test_main_bus_devices(self, reporting, dut, checkpoint):
        found = dut.firmware.i2c_devices('main', checkpoint=checkpoint)
        with reporting.step('Verify the expander, PD controller, USB-C mux, fuel gauge and charger answered'):
            missing = {address: name for address, name in MCU_MAIN_BUS_DEVICES.items() if address not in found}
            assert not missing, f'MCU main I2C bus is missing {missing}; found {found}'
