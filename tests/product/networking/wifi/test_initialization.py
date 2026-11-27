"""Linux initialization tests for networking/wifi."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline, pytest.mark.wifi]


@allure.epic('Networking')
@allure.feature('Wi-Fi initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Wi-Fi',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network', 'Wi-Fi'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestWifiInitialization:
    @allure.title('Verify the Wi-Fi PHY and network interface')
    def test_wifi_initialized(self, devices, reporting):
        radio = require(devices['wifi'], 'On-board Wi-Fi PHY', driver='mt7921u', usb_id='0e8d:7961', reporting=reporting)
        require(devices['net'], 'Wi-Fi network interface', driver='mt7921u', phy80211=radio['phy'], reporting=reporting)
