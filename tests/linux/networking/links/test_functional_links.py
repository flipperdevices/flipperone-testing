"""Finite product-network traffic using explicitly reserved independent peers.

The access point case boots a clone of the Router profile first. The desktop has no access point.
"""
from fone_testing.sdk import Dut, Profile
from ipaddress import IPv4Interface, IPv4Network
import hashlib

import allure
import pytest

from fone_testing.platforms.linux.network_links import frequency_band, load_topology
from fone_testing.platforms.linux.remote.network_link import payload
from fone_testing.platforms.linux.wifi import reference_digests
from tests.linux.profiles.assertions import (
    created as verify_created, active as verify_active, restored as verify_restored,
)

pytestmark = pytest.mark.fone_platform('linux')


# The Router cases tell the kernel where the stand is, as the product's user would;
# without a country the kernel forbids the profile's 5 GHz access point.
COUNTRY = 'GB'
PAYLOAD_BYTES = 256 * 1024


def assert_payload_exchange(result, reporting, *, peer_hashes):
    client, server = result['client'], result['server']
    with reporting.step('Verify both endpoints completed this fresh exchange'):
        assert client.get('status') == server.get('status') == 'passed', result
        assert client.get('nonce') == server.get('nonce') == result['nonce'], result
    with reporting.step('Verify both endpoints transferred 256 KiB in each direction'):
        for field in ('upload_bytes', 'download_bytes'):
            assert client.get(field) == server.get(field) == PAYLOAD_BYTES, result
    expected = (tuple(hashlib.sha256(payload(result['nonce'], direction)).hexdigest() for direction in ('up', 'down'))
                if peer_hashes else reference_digests(result['nonce']))
    with reporting.step('Compare both endpoints with the fresh reference upload and download SHA-256'):
        for field, digest in zip(('upload_sha256', 'download_sha256'), expected):
            assert client.get(field) == server.get(field) == digest, result
        if peer_hashes:
            assert server.get('download_ack_sha256') == expected[1], result


def assert_data_path(observed, reporting):
    with reporting.step('Verify the data address, carrier and route use the reserved interface'):
        assert observed['address'] in observed['addresses'], observed
        assert observed['carrier'] == '1', observed
        assert len(observed['routes']) == 1, observed
        assert observed['route_device'] == observed['interface'], observed


def link(request, dut: Dut, kind, access_point=None):
    topology = load_topology(request.config.getoption('--network-links-config'), kind)
    if access_point:
        topology.update(ssid=access_point['ssid'], band=access_point['band'],
                        wifi_interface=access_point['interface'])
    if topology.get('peer', {}).get('type') == 'mikrotik':
        return dut.linux.network_links(topology, router=request.getfixturevalue('wifi_peer'))
    return dut.linux.network_links(topology)


@pytest.fixture
def network_link(request, dut: Dut):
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
    @pytest.mark.fone_identity('69b940bfd68f35b566fd1845674a7141', testops_id=16368,
        legacy_full_name='tests.product.networking.links.test_functional_links.TestFunctionalNetworkLinks#test_usb_ncm_payload_exchange')
    def test_usb_ncm_payload_exchange(self, network_link, reporting, verify_selected_candidate):
        verify_selected_candidate()
        with network_link.connect('usb') as observed:
            assert_data_path(observed['dut'], reporting)
            assert_data_path(observed['peer'], reporting)
            with reporting.step('Verify both USB endpoints identify the intended DUT through NCM'):
                serial = network_link.topology['usb_serial']
                assert observed['dut']['interface'] == 'flipusb0', observed
                gadgets = observed['dut']['usb_gadgets']
                assert len(gadgets) == 1 and gadgets[0]['vendor'] == '0x37c1', observed
                assert set(gadgets[0]['serials']) == {serial}, observed
                assert observed['dut']['usb_serial'] == serial, observed
                assert observed['peer']['usb_serial'] == serial, observed
                assert observed['peer']['usb_vendor'] == '37c1', observed
                assert observed['peer']['driver'] == 'cdc_ncm', observed
            result = network_link.exchange()
            assert_payload_exchange(result, reporting, peer_hashes=True)

    @pytest.mark.parametrize('band,name', [('5ghz', 'FlipperOne_5GHz_'), ('2ghz', 'FlipperOne_2GHz_')],
                             ids=['5ghz', '2ghz'])
    @allure.title('Router Wi-Fi AP serves its associated DHCP client and finite bidirectional traffic')
    @pytest.mark.fone_identity('662870741a685e5d754f2c45c63a4046', testops_id=16376,
        legacy_full_name='tests.product.networking.links.test_functional_links.TestFunctionalNetworkLinks#test_router_ap_payload_exchange')
    def test_router_ap_payload_exchange(self, request, dut: Dut, profile_session, reporting, band, name, ensure_router_profile, verify_selected_candidate):
        verify_selected_candidate()
        ensure_router_profile()
        access_point = dut.linux.access_point
        try:
            access_point.set_country(COUNTRY)
            with profile_session(Profile.ROUTER) as scenario:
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
                        assert started['access_points'][0]['band'] == band, started
                        assert started['services']['router-lan-bridge'] == 'active', started
                        assert any(row.startswith('br-lan ') for row in started['bridge']), started
                    network_link = link(request, dut, 'ap', started['access_points'][0])
                    mikrotik_peer = network_link.router is not None
                    with network_link.connect('ap') as observed:
                        peer = observed['peer']
                        assert_data_path(observed['dut'], reporting)
                        if not mikrotik_peer:
                            assert_data_path(peer, reporting)
                        with reporting.step('Verify the DUT radio advertises the expected AP on its data bridge'):
                            ap = observed['dut']
                            assert ap['mode'] == 'AP' and ap['ssid'] == network_link.topology['ssid'], observed
                            if network_link.topology['wifi_interface'] != ap['interface']:
                                assert ap['bridge'] == ap['interface'], observed
                        with reporting.step('Verify the peer uses this DUT access point on the requested band'):
                            assert observed['dut']['bssid'] == peer['bssid'], observed
                            radio = observed['dut'] if mikrotik_peer else peer
                            assert frequency_band(radio['frequency']) == band, observed
                        with reporting.step('Verify the peer obtained its DHCP lease from the DUT'):
                            if mikrotik_peer:
                                address = IPv4Interface(peer['address'])
                                assert peer['dhcp_server'] == network_link.topology['address'], observed
                                assert address.network == IPv4Network(network_link.topology['subnet']), observed
                                assert str(address.ip) != network_link.topology['address'], observed
                            else:
                                assert peer['wifi_interface'] == peer['interface'], observed
                                assert peer['ipv4_method'] == 'auto', observed
                                assert peer['dhcp_servers'] == [network_link.topology['address']], observed
                        result = network_link.exchange()
                        if mikrotik_peer:
                            with reporting.step('Verify the station kept its association and DHCP lease during transfer'):
                                assert result['client']['station_before'] == result['client']['station_after'], result
                                for field in ('bssid', 'dhcp_server', 'address'):
                                    assert result['client'].get(field) == peer.get(field), result
                        assert_payload_exchange(result, reporting, peer_hashes=not mikrotik_peer)
                    # Last, so a profile that serves its client but boots degraded still shows both facts.
                    verify_active(scenario.runtime(), original, created, reporting=reporting)
                finally:
                    access_point.clear_fallback()
            verify_restored(scenario.restored, original, reporting=reporting)
        finally:
            access_point.set_country('00')
