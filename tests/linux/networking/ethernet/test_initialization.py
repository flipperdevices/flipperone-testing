"""Linux initialization tests for networking/ethernet."""
import allure
import pytest
from tests.linux.assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Networking')
@allure.feature('Ethernet initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Ethernet',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network', 'Ethernet'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestEthernetInitialization:
    @pytest.mark.parametrize('alias', ['ethernet0', 'ethernet1'])
    @allure.title('Ethernet initialization: {alias}')
    @pytest.mark.fone_identity('988be06b44d115d400af8c8e580b40ce', testops_id=14925,
        legacy_full_name='tests.product.networking.ethernet.test_initialization.TestEthernetInitialization#test_ethernet_initialized')
    def test_ethernet_initialized(self, devices, alias, reporting):
        with reporting.step(f'Verify the device tree defines the {alias} alias'):
            of_path = devices['ethernet_aliases'][alias]
            assert of_path, f'Device-tree alias {alias} missing'
        interface = require(devices['net'], f'Ethernet interface {alias}', of_path=of_path, driver='rk_gmac-dwmac',
                            reporting=reporting)
        with reporting.step(f'Verify {alias} has a bound PHY driver'):
            assert interface['phy_driver'], f'{alias}: Ethernet PHY driver not bound: {interface}'
