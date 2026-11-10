"""Wi-Fi connection, network switching and reconfiguration tests."""
import allure
import secrets
from dataclasses import asdict
import ipaddress

import pytest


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
    component='Wi-Fi',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='Network',
    systems=('CPU Linux', 'Network'),
    interfaces=('CLI', 'Network'),
    release_lanes=('Nightly', 'Regression'),
    criticality='High',
)
class TestWifiConnectivity:
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    @pytest.mark.parametrize('security', ['open', 'wpa2', 'wpa3'])
    @allure.title('Wi-Fi connection: {security}, {band}')
    def test_wifi_connection(self, wifi_aps, dut, band, security, reporting):
        password = '' if security == 'open' else secrets.token_urlsafe(18)
        ap = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-' + security, band=band,
                             security=security, passphrase=password)
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)

    @allure.title('Verify switching between Wi-Fi networks A, B and A')
    def test_wifi_switches_networks(self, wifi_aps, dut, reporting):
        first = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-first',
                                passphrase=secrets.token_urlsafe(18))
        second = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-second', band='5ghz',
                                 passphrase=secrets.token_urlsafe(18))
        result = dut.wifi.switch(first, second, first)
        with reporting.step('Verify the DUT joined the first, the second and again the first network'):
            assert [row.bssid for row in result] == [first.bssid, second.bssid, first.bssid]
        for connection, ap in zip(result, (first, second, first)):
            assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)

    @allure.title('Verify reconnection after Wi-Fi SSID and password rotation')
    def test_wifi_reconfigures_and_reconnects(self, wifi_aps, dut, reporting):
        ap = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-before',
                             passphrase=secrets.token_urlsafe(18))
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)
        wifi_aps.update(ap, ssid='FONE-' + wifi_aps.token[:8] + '-after',
                        hidden=True, passphrase=secrets.token_urlsafe(18))
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)


@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(
    component='Wi-Fi', suite='Connectivity', level='Integration', intent='Business',
    primary_system='Network', systems=('CPU Linux', 'Network'), interfaces=('CLI', 'Network'),
    release_lanes=('Nightly', 'Regression'), criticality='High',
)
class TestHiddenWifiConnectivity:
    @allure.title('Join a hidden Wi-Fi SSID and restore the original connection')
    def test_hidden_wifi_connection(self, wifi_aps, dut, reporting):
        ap = wifi_aps.create('FONE-' + wifi_aps.token[:8] + '-hidden', hidden=True,
                             passphrase=secrets.token_urlsafe(18))
        connection = dut.wifi.connect(ap)
        assert_wifi_connection(connection, ap, wifi_aps.info['subnet'], reporting)
