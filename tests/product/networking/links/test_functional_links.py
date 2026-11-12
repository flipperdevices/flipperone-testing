"""Finite product-network traffic using explicitly reserved independent peers.

The access point case boots a clone of the Router profile first: Desktop runs no access point.
"""
import allure
import pytest

from fone_testing.domains.networking.links.client import AccessPoint, NetworkLinks, load_topology
from tests.product.profiles.assertions import (
    created as verify_created, active as verify_active, restored as verify_restored,
)

pytestmark = pytest.mark.fone_platform('linux')


def link(request, dut, kind):
    topology = load_topology(request.config.getoption('--network-links-config'), kind)
    if topology.get('peer', {}).get('type') == 'mikrotik':
        return NetworkLinks(dut.wifi.context, topology, router=request.getfixturevalue('wifi_aps'))
    return NetworkLinks(dut.wifi.context, topology)


@pytest.fixture
def network_link(request, dut):
    return link(request, dut, request.param)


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

    @allure.title('Router Wi-Fi AP serves its associated DHCP client and finite bidirectional traffic')
    def test_router_ap_payload_exchange(self, request, dut, reporting):
        with dut.profiles.scenario('Router') as scenario:
            original = scenario.original
            created = scenario.create()
            verify_created(original, created, reporting=reporting)
            scenario.boot(created['name'], created['subvolume'])
            access_point = AccessPoint(dut.wifi.context)
            try:
                # The profile's own units bring the radio up after login is possible.
                started = access_point.started()
                with reporting.step('Verify the profile runs one access point on a bridged router LAN'):
                    assert len(started['access_points']) == 1, started
                    assert started['services']['router-lan-bridge'] == 'active', started
                    assert any(row.startswith('br-lan ') for row in started['bridge']), started
                link(request, dut, 'ap').verify('ap')
                # Last, so a profile that serves its client but boots degraded still shows both facts.
                verify_active(scenario.runtime(), original, created, reporting=reporting)
            finally:
                access_point.clear_fallback()
        verify_restored(scenario.restored, original, reporting=reporting)
