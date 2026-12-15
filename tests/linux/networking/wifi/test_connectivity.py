"""Wi-Fi connection, network switching and reconfiguration tests."""
from fone_testing.sdk import Dut
import allure
import secrets
from dataclasses import asdict, replace
import ipaddress

import pytest

from fone_testing.platforms.linux.wifi import reference_digests, WifiConnection

PAYLOAD_BYTES = 256 * 1024


def assert_connections(reply, aps, reporting):
    with reporting.step('Verify every requested Wi-Fi connection completed'):
        assert reply['exit_code'] == 0 and reply.get('status') == 'passed', reply
        assert len(reply['connections']) == len(aps), reply
    return tuple(WifiConnection(**row) for row in reply['connections'])


def assert_wifi_transfer(transfer, reporting):
    with reporting.step('Verify both endpoints completed a fresh 256 KiB exchange with matching SHA-256'):
        client, server = transfer['client'], transfer['server']
        nonce = transfer['nonce']
        upload, download = reference_digests(nonce)
        expected = {'upload_bytes': PAYLOAD_BYTES, 'download_bytes': PAYLOAD_BYTES,
                    'upload_sha256': upload, 'download_sha256': download}
        reporting.attach_json('Wi-Fi transfer comparison', {'expected': expected, 'observed': transfer})
        assert client.get('status') == server.get('status') == 'passed', transfer
        assert client.get('nonce') == server.get('nonce') == nonce, transfer
        assert client.get('address') == transfer['address'], transfer
        for field in ('upload_bytes', 'download_bytes'):
            assert client.get(field) == server.get(field) == PAYLOAD_BYTES, transfer
        assert server.get('upload_sha256') == upload, 'Wi-Fi upload checksum differs from the reference'
        assert server.get('download_sha256') == download, 'Wi-Fi download checksum differs from the reference'
        assert client.get('upload_sha256') == upload, 'Router upload checksum differs from the reference'
        assert client.get('download_sha256') == download, 'Router download checksum differs from the reference'
        assert client['lease_before'] == client['lease_after'], transfer


def assert_link_down(reply, reporting):
    with reporting.step('Verify the DUT observed the Wi-Fi link down during the interruption'):
        assert reply.get('status') == 'passed' and reply.get('link') == 'down', reply
        assert not reply.get('timed_out', False), reply
        assert reply.get('carrier') != '1', reply


def assert_rejoined(reply, reporting):
    with reporting.step('Verify the DUT rejoined automatically'):
        assert reply.get('status') == 'passed' and reply.get('link') == 'up', reply
        assert not reply.get('timed_out', False), reply
        assert reply['active_connection'] == reply['profile'], reply
    return WifiConnection(**reply['connection'])


def assert_wifi_connection(connection, ap, subnet, reporting):
    with reporting.step(f'Verify the connection to {ap.ssid}: identity, addressing, gateway traffic '
                        'and management route'):
        expected = {name: getattr(ap, name) for name in ('ssid', 'bssid', 'band', 'security')}
        reporting.attach_json('Wi-Fi connection comparison', {'expected': expected, 'observed': asdict(connection)})
        for name, value in expected.items():
            assert getattr(connection, name) == value, f'Unexpected Wi-Fi {name}'
        assert connection.address, 'No DHCP address was observed'
        assert ipaddress.ip_address(connection.address) in ipaddress.ip_network(subnet), 'Wrong DHCP subnet'
        assert (connection.channel > 14) == (ap.band == '5ghz'), 'Wrong Wi-Fi channel band'
        assert connection.gateway_ping_exit_code == 0, 'Wi-Fi gateway traffic failed'
        assert connection.routes_after == connection.routes_before, 'Wi-Fi changed the management route'


pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.fone_metadata(
    test_type='Functional', component='Wi-Fi', suite='Connectivity', level='Integration',
    intent='Technical', primary_system='Network', systems=('CPU Linux', 'Network'),
    interfaces=('CLI', 'Network'), release_lanes=('RC', 'Nightly', 'Regression'), criticality='High',
)]


@allure.epic("Networking")
@allure.feature("Wi-Fi connectivity")
class TestWifiConnectivity:
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    @pytest.mark.parametrize('security', ['open', 'wpa2', 'wpa3'])
    @allure.title('Wi-Fi connection: {security}, {band}')
    @pytest.mark.fone_identity('f34cdcec9eedc8c1142ab433165fabae', testops_id=14931,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestWifiConnectivity#test_wifi_connection')
    def test_wifi_connection(self, wifi_ap, dut: Dut, band, security, reporting):
        password = '' if security == 'open' else secrets.token_urlsafe(18)
        _, ap = wifi_ap(security, band=band, security=security, passphrase=password)
        reply = dut.linux.wifi.connect(ap)
        connection = assert_connections(reply, (ap,), reporting)[0]
        assert_wifi_connection(connection, ap, ap.subnet, reporting)

    @allure.title('Verify switching between Wi-Fi networks A, B and A')
    @pytest.mark.fone_identity('ffeb2949f59ef8c5ac5408fdee890c98', testops_id=14924,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestWifiConnectivity#test_wifi_switches_networks')
    def test_wifi_switches_networks(self, wifi_ap, dut: Dut, reporting):
        _, first = wifi_ap('first', passphrase=secrets.token_urlsafe(18))
        _, second = wifi_ap('second', band='5ghz', passphrase=secrets.token_urlsafe(18))
        reply = dut.linux.wifi.switch(first, second, first)
        result = assert_connections(reply, (first, second, first), reporting)
        with reporting.step('Verify the DUT joined the first, the second and again the first network'):
            assert [row.bssid for row in result] == [first.bssid, second.bssid, first.bssid]
        for connection, ap in zip(result, (first, second, first)):
            assert_wifi_connection(connection, ap, ap.subnet, reporting)

    @allure.title('Verify reconnection after Wi-Fi SSID and password rotation')
    @pytest.mark.fone_identity('87e09b546312019e13bfdb848f9ba276', testops_id=14947,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestWifiConnectivity#test_wifi_reconfigures_and_reconnects')
    def test_wifi_reconfigures_and_reconnects(self, wifi_ap, wifi_router, dut: Dut, reporting):
        ap_id, ap = wifi_ap('before', passphrase=secrets.token_urlsafe(18))
        reply = dut.linux.wifi.connect(ap)
        connection = assert_connections(reply, (ap,), reporting)[0]
        assert_wifi_connection(connection, ap, ap.subnet, reporting)
        ssid, passphrase = ap.ssid.removesuffix('before') + 'after', secrets.token_urlsafe(18)
        reporting.register_secret(passphrase)
        with reporting.step('Rotate the test AP SSID and passphrase'):
            configured = wifi_router.configure_access_point(ap_id, ssid=ssid, passphrase=passphrase, hidden=True)
        ap = replace(ap, ssid=ssid, bssid=configured.bssid, hidden=True, passphrase=passphrase)
        reply = dut.linux.wifi.connect(ap)
        connection = assert_connections(reply, (ap,), reporting)[0]
        assert_wifi_connection(connection, ap, ap.subnet, reporting)

    @allure.title('Rejoin Wi-Fi automatically after the original SSID is restored')
    @pytest.mark.fone_identity('4df7cd7d9ee1524bc43d750d7a952d6c', testops_id=17427,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestWifiConnectivity#test_wifi_rejoins_after_ssid_restore')
    def test_wifi_rejoins_after_ssid_restore(self, wifi_ap, wifi_router, dut: Dut, reporting):
        ap_id, ap = wifi_ap('original', passphrase=secrets.token_urlsafe(18))
        with dut.linux.wifi.hold(ap) as station:
            assert_wifi_connection(station.initial, ap, ap.subnet, reporting)
            with reporting.step('Change the SSID of the connected access point'):
                wifi_router.configure_access_point(ap_id, ssid=ap.ssid.removesuffix('original') + 'renamed')
            assert_link_down(station.wait_down(), reporting)
            with reporting.step('Restore the original SSID'):
                wifi_router.configure_access_point(ap_id, ssid=ap.ssid)
            after = assert_rejoined(station.wait_up(), reporting)
            assert_wifi_connection(after, ap, ap.subnet, reporting)



@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(intent='Business')
class TestHiddenWifiConnectivity:
    @allure.title('Join a hidden Wi-Fi SSID and restore the original connection')
    @pytest.mark.fone_identity('8b50e152df7ca39e0737765dbd7bb698', testops_id=16367,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestHiddenWifiConnectivity#test_hidden_wifi_connection')
    def test_hidden_wifi_connection(self, wifi_ap, dut: Dut, reporting, verify_selected_candidate):
        verify_selected_candidate()
        _, ap = wifi_ap('hidden', hidden=True, passphrase=secrets.token_urlsafe(18))
        reply = dut.linux.wifi.connect(ap)
        connection = assert_connections(reply, (ap,), reporting)[0]
        assert_wifi_connection(connection, ap, ap.subnet, reporting)


@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(intent='Business')
class TestWifiStationTransfer:
    @allure.title('Transfer reference data over Wi-Fi before and after an access point interruption')
    @pytest.mark.fone_identity('4e0f360c7a468ee29b1a5ca4aca4d9fa', testops_id=17064,
        legacy_full_name='tests.product.networking.wifi.test_connectivity.TestWifiStationTransfer#test_wifi_transfer_survives_interruption')
    def test_wifi_transfer_survives_interruption(self, wifi_ap, wifi_peer, dut: Dut, reporting, verify_selected_candidate):
        verify_selected_candidate()
        # WPA2 on 2.4 GHz; create() registers the passphrase with the report sanitizer.
        ap_id, ap = wifi_ap('transfer', passphrase=secrets.token_urlsafe(18))
        wifi_peer.require_fetch()
        with dut.linux.wifi.hold(ap, payload=True) as station:
            assert_wifi_connection(station.initial, ap, ap.subnet, reporting)
            first = station.exchange(wifi_peer, stage='first exchange')
            assert_wifi_transfer(first, reporting)
            with reporting.step('Disable the access point'):
                wifi_peer.mikrotik.disable_access_point(ap_id)
            down = station.wait_down()
            assert_link_down(down, reporting)
            with reporting.step('Enable the access point and verify its original BSSID'):
                restored = wifi_peer.mikrotik.enable_access_point(ap_id)
                assert restored.bssid == ap.bssid, 'The access point came back with another BSSID'
            up = station.wait_up()
            after = assert_rejoined(up, reporting)
            assert_wifi_connection(after, ap, ap.subnet, reporting)
            second = station.exchange(wifi_peer, connection=after, stage='second exchange')
            with reporting.step('Verify the second exchange used fresh data after recovery'):
                assert second['nonce'] != first['nonce'], 'The second exchange reused the first data'
            assert_wifi_transfer(second, reporting)
