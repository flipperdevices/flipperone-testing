"""Linux initialization tests for firmware."""
import allure
import pytest
from tests.product.linux_assertions import require_i2c


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Linux MCU driver initialization')
@pytest.mark.fone_metadata(
    component='MCU',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestFirmwareInitialization:
    @allure.title('Verify the Linux MCU driver is initialized')
    def test_mcu_initialized(self, devices, reporting):
        require_i2c(devices, 'flipper,one-mcu', 'flipper-one-mcu', reporting=reporting)
