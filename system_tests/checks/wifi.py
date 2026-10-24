"""The same connectivity scenarios in standalone Wi-Fi checks and nightly."""
import secrets

import pytest


class WifiConnectivityChecks:
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    @pytest.mark.parametrize('security', ['open', 'wpa2', 'wpa3'])
    def test_wifi_connection(self, wifi_aps, wifi_client, band, security):
        password = '' if security == 'open' else secrets.token_urlsafe(18)
        ap = wifi_aps.create('FO-' + wifi_aps.token[:8] + '-' + security, band=band,
                             security=security, passphrase=password)
        wifi_client.connect(wifi_aps, ap)

    def test_wifi_switches_networks(self, wifi_aps, wifi_client):
        first = wifi_aps.create('FO-' + wifi_aps.token[:8] + '-first',
                                passphrase=secrets.token_urlsafe(18))
        second = wifi_aps.create('FO-' + wifi_aps.token[:8] + '-second', band='5ghz',
                                 passphrase=secrets.token_urlsafe(18))
        result = wifi_client.connect(wifi_aps, first, second, first)
        assert [row['bssid'] for row in result['connections']] == [first.bssid, second.bssid, first.bssid]

    def test_wifi_reconfigures_and_reconnects(self, wifi_aps, wifi_client):
        ap = wifi_aps.create('FO-' + wifi_aps.token[:8] + '-before',
                             passphrase=secrets.token_urlsafe(18))
        wifi_client.connect(wifi_aps, ap)
        wifi_aps.update(ap, ssid='FO-' + wifi_aps.token[:8] + '-after',
                        hidden=True, passphrase=secrets.token_urlsafe(18))
        wifi_client.connect(wifi_aps, ap)
