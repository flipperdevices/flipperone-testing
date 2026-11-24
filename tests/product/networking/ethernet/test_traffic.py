"""Product checks for ethernet."""
import allure
import pytest


@allure.epic('Networking')
@allure.feature('Ethernet traffic')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Ethernet',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network', 'Ethernet'),
    interfaces=('CLI', 'Ethernet'),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestEthernetTraffic:
    @pytest.mark.parametrize('direction', ['forward', 'reverse'])
    @allure.title('Ethernet transfer: {direction}')
    def test_ethernet_transfer(self, direction, reporting, dut):
        dut.ethernet.transfer(direction)
