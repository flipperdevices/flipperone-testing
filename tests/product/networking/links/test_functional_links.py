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


# The Router cases tell the kernel where the stand is, as the product's user would;
# without a country the kernel forbids the profile's 5 GHz access point.
COUNTRY = 'GB'


def link(request, dut, kind, access_point=None):
    topology = load_topology(request.config.getoption('--network-links-config'), kind)
    if access_point:
        topology.update(ssid=access_point['ssid'], band=access_point['band'],
                        wifi_interface=access_point['interface'])
    if topology.get('peer', {}).get('type') == 'mikrotik':
        return NetworkLinks(dut.wifi.context, topology, router=request.getfixturevalue('wifi_peer'))
    return NetworkLinks(dut.wifi.context, topology)


@pytest.fixture
def network_link(request, dut):
    return link(request, dut, request.param)


@allure.epic('Networking')
@allure.feature('Product network links')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Product network links', suite='Connectivity', level='Integration',
    intent='Business', primary_system='CPU Linux',
    systems=('CPU Linux', 'Network'), interfaces=('CLI', 'Network'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High',
)
class TestFunctionalNetworkLinks:
    @pytest.mark.parametrize('network_link', ['usb'], indirect=True)
    @allure.title('USB NCM exchanges complete finite payloads with its physical host')
    def test_usb_ncm_payload_exchange(self, network_link):
        network_link.verify('usb')

    @pytest.mark.wifi
    @pytest.mark.parametrize('band,name', [('5ghz', 'FlipperOne_5GHz_'), ('2ghz', 'FlipperOne_2GHz_')],
                             ids=['5ghz', '2ghz'])
    @allure.title('Router Wi-Fi AP serves its associated DHCP client and finite bidirectional traffic')
    def test_router_ap_payload_exchange(self, request, dut, reporting, band, name):
        dut.profiles.ensure_router()
        access_point = AccessPoint(dut.wifi.context)
        try:
            access_point.set_country(COUNTRY)
            with dut.profiles.scenario('Router') as scenario:
                original = scenario.original
                created = scenario.create()
                verify_created(original, created, reporting=reporting)
                scenario.boot(created['name'], created['subvolume'])
                try:
                    if band == '2ghz':
                        access_point.serve_2ghz()
                    # The profile's own units bring the radio up after login is possible.
                    started = access_point.started(band)
                    with reporting.step('Verify the profile runs one access point on a bridged router LAN'):
                        assert len(started['access_points']) == 1, started
                        assert started['access_points'][0]['ssid'].startswith(name), started
                        assert started['services']['router-lan-bridge'] == 'active', started
                        assert any(row.startswith('br-lan ') for row in started['bridge']), started
                    link(request, dut, 'ap', started['access_points'][0]).verify('ap')
                    # Last, so a profile that serves its client but boots degraded still shows both facts.
                    verify_active(scenario.runtime(), original, created, reporting=reporting)
                finally:
                    access_point.clear_fallback()
            verify_restored(scenario.restored, original, reporting=reporting)
        finally:
            access_point.set_country('00')
