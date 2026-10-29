"""MCU ownership of the shared power bus while Linux is stopped."""
import allure
import pytest


pytestmark = pytest.mark.fone_platform('mcu')

# The MCU power, PD and USB mux services drive these chips in power-bank mode.
MAIN_BUS_DEVICES = {
    '0x20': 'PCAL6416 GPIO expander',
    '0x22': 'FUSB302 USB-PD controller',
    '0x47': 'HD3SS3220 USB-C mux',
    '0x55': 'BQ28Z620 fuel gauge',
    '0x6b': 'BQ25792 charger',
}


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
        missing = {address: name for address, name in MAIN_BUS_DEVICES.items() if address not in found}
        assert not missing, f'MCU main I2C bus is missing {missing}; found {found}'
