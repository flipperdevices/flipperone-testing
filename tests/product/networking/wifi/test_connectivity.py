"""Wi-Fi connection, network switching and reconfiguration tests."""
import allure
import secrets
from dataclasses import asdict, replace
import ipaddress

import pytest

from fone_testing.domains.networking.wifi.client import reference_digests

PAYLOAD_BYTES = 256 * 1024


def assert_wifi_transfer(transfer, reporting):
    with reporting.step('Verify the reference data exchange over Wi-Fi: complete in both directions '
                        'and SHA-256 equal to the reference'):
        upload, download = reference_digests(transfer.nonce)
        expected = {'upload_bytes': PAYLOAD_BYTES, 'download_bytes': PAYLOAD_BYTES,
                    'upload_sha256': upload, 'download_sha256': download}
        observed = {name: getattr(transfer, name) for name in expected}
        reporting.attach_json('Wi-Fi transfer comparison', {'nonce': transfer.nonce, 'address': transfer.address,
                                                             'expected': expected, 'observed': observed})
        assert transfer.upload_bytes == PAYLOAD_BYTES, 'Incomplete Wi-Fi upload'
        assert transfer.download_bytes == PAYLOAD_BYTES, 'Incomplete Wi-Fi download'
        assert transfer.upload_sha256 == upload, 'Wi-Fi upload checksum differs from the reference'
        assert transfer.download_sha256 == download, 'Wi-Fi download checksum differs from the reference'


def assert_wifi_connection(connection, ap, subnet, reporting):
    with reporting.step(f'Verify the connection to {ap.ssid}: identity, addressing, gateway traffic '
                        'and management route'):
        expected = {name: getattr(ap, name) for name in ('ssid', 'bssid', 'band', 'security')}
        reporting.attach_json('Wi-Fi connection comparison', {'expected': expected, 'observed': asdict(connection)})
        for name, value in expected.items():
            assert getattr(connection, name) == value, f'Unexpected Wi-Fi {name}'
        assert ipaddress.ip_address(connection.address) in ipaddress.ip_network(subnet), 'Wrong DHCP subnet'
        assert (connection.channel > 14) == (ap.band == '5ghz'), 'Wrong Wi-Fi channel band'
        assert connection.gateway_ping == 'passed', 'Wi-Fi gateway traffic failed'
        assert connection.default_route_unchanged, 'Wi-Fi changed the management route'


pytestmark = pytest.mark.fone_platform('linux')


@allure.epic("Networking")
@allure.feature("Wi-Fi connectivity")
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Wi-Fi',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='Network',
    systems=('CPU Linux', 'Network'),
    interfaces=('CLI', 'Network'),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='High',
)
class TestWifiConnectivity:
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    @pytest.mark.parametrize('security', ['open', 'wpa2', 'wpa3'])
    @allure.title('Wi-Fi connection: {security}, {band}')
    def test_wifi_connection(self, wifi_ap, dut, band, security, reporting):
        password = '' if security == 'open' else secrets.token_urlsafe(18)
        _, ap = wifi_ap(security, band=band, security=security, passphrase=password)
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, ap.subnet, reporting)

    @allure.title('Verify switching between Wi-Fi networks A, B and A')
    def test_wifi_switches_networks(self, wifi_ap, dut, reporting):
        _, first = wifi_ap('first', passphrase=secrets.token_urlsafe(18))
        _, second = wifi_ap('second', band='5ghz', passphrase=secrets.token_urlsafe(18))
        result = dut.wifi.switch(first, second, first)
        with reporting.step('Verify the DUT joined the first, the second and again the first network'):
            assert [row.bssid for row in result] == [first.bssid, second.bssid, first.bssid]
        for connection, ap in zip(result, (first, second, first)):
            assert_wifi_connection(connection, ap, ap.subnet, reporting)

    @allure.title('Verify reconnection after Wi-Fi SSID and password rotation')
    def test_wifi_reconfigures_and_reconnects(self, wifi_ap, wifi_router, dut, reporting):
        path, ap = wifi_ap('before', passphrase=secrets.token_urlsafe(18))
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, ap.subnet, reporting)
        ssid, passphrase = ap.ssid.removesuffix('before') + 'after', secrets.token_urlsafe(18)
        reporting.register_secret(passphrase)
        with reporting.step('Rotate the test AP SSID and passphrase'):
            wifi_router.update(path, {'configuration.ssid': ssid, 'configuration.hide-ssid': True,
                                      'security.passphrase': passphrase})
            observed = wifi_router.get(path, params={'.proplist': 'configuration.ssid,mac-address'})
            assert observed['configuration.ssid'] == ssid, 'The router did not confirm the new SSID'
        ap = replace(ap, ssid=ssid, bssid=observed['mac-address'].lower(), hidden=True, passphrase=passphrase)
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, ap.subnet, reporting)

@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Wi-Fi', suite='Connectivity', level='Integration', intent='Business',
    primary_system='Network', systems=('CPU Linux', 'Network'), interfaces=('CLI', 'Network'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High',
)
class TestHiddenWifiConnectivity:
    @allure.title('Join a hidden Wi-Fi SSID and restore the original connection')
    def test_hidden_wifi_connection(self, wifi_aps, dut, reporting):
        ap = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-hidden', hidden=True,
                             passphrase=secrets.token_urlsafe(18))
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)


@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Wi-Fi', suite='Connectivity', level='Integration', intent='Business',
    primary_system='Network', systems=('CPU Linux', 'Network'), interfaces=('CLI', 'Network'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High',
)
class TestWifiStationTransfer:
    @allure.title('Transfer reference data over Wi-Fi before and after an access point interruption')
    def test_wifi_transfer_survives_interruption(self, wifi_aps, dut, reporting):
        # WPA2 on 2.4 GHz; create() registers the passphrase with the report sanitizer.
        ap = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-transfer', passphrase=secrets.token_urlsafe(18))
        transfer = dut.wifi.transfer_across_interruption(ap)
        subnet = wifi_aps.info['subnet']
        assert_wifi_connection(transfer.before, ap, subnet, reporting)
        assert_wifi_transfer(transfer.first, reporting)
        with reporting.step('Verify the Wi-Fi link was down while the access point was disabled'):
            reporting.attach_json('Wi-Fi link interruption', asdict(transfer.interruption))
            assert transfer.interruption.carrier != '1', 'The Wi-Fi link never went down'
        assert_wifi_connection(transfer.after, ap, subnet, reporting)
        with reporting.step('Verify the DUT rejoined the same network and exchanged fresh data'):
            assert transfer.after.ssid == transfer.before.ssid, 'The DUT rejoined another SSID'
            assert transfer.after.bssid == transfer.before.bssid, 'The DUT rejoined another BSSID'
            assert transfer.second.nonce != transfer.first.nonce, 'The second exchange reused the first data'
        assert_wifi_transfer(transfer.second, reporting)
