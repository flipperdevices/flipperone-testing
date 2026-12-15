"""Linux initialization tests for networking/bluetooth."""
import allure
import pytest
from tests.linux.assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Networking')
@allure.feature('Bluetooth initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Bluetooth',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestBluetoothInitialization:
    @allure.title('Verify the Bluetooth HCI driver')
    @pytest.mark.fone_identity('7ecdce3aa577df7307f8db67a2564fc6', testops_id=14921,
        legacy_full_name='tests.product.networking.bluetooth.test_initialization.TestBluetoothInitialization#test_bluetooth_initialized')
    def test_bluetooth_initialized(self, devices, reporting):
        require(devices['bluetooth'], 'On-board Bluetooth HCI', driver='btusb', usb_id='0e8d:7961', reporting=reporting)
