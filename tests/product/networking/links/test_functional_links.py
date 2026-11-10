"""Finite product-network traffic using explicitly reserved independent peers."""
import allure
import pytest

from fone_testing.domains.networking.links.client import NetworkLinks, load_topology

pytestmark = pytest.mark.fone_platform('linux')


@pytest.fixture
def network_link(request, dut):
    kind = request.param
    topology = load_topology(request.config.getoption('--network-links-config'), kind)
    if topology.get('peer', {}).get('type') == 'mikrotik':
        return NetworkLinks(dut.wifi.context, topology, router=request.getfixturevalue('wifi_aps'))
    return NetworkLinks(dut.wifi.context, topology)


@allure.epic('Networking')
@allure.feature('Product network links')
@pytest.mark.fone_metadata(
    component='Product network links', suite='Connectivity', level='Integration',
    intent='Business', primary_system='CPU Linux',
    systems=('CPU Linux', 'Network'), interfaces=('CLI', 'Network'),
    release_lanes=('Nightly', 'Regression'), criticality='High',
)
class TestFunctionalNetworkLinks:
    @pytest.mark.parametrize('network_link', ['usb'], indirect=True)
    @allure.title('USB NCM exchanges complete finite payloads with its physical host')
    def test_usb_ncm_payload_exchange(self, network_link):
        network_link.verify('usb')

    @pytest.mark.parametrize('network_link', ['ap'], indirect=True)
    @allure.title('Router Wi-Fi AP serves its associated DHCP client and finite bidirectional traffic')
    def test_router_ap_payload_exchange(self, network_link):
        network_link.verify('ap')
