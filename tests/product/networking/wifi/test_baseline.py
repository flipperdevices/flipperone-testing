"""Observe the existing Wi-Fi connection without reconfiguring it."""
import ipaddress

import allure
import pytest

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.device_baseline]


@allure.epic('Networking')
@allure.feature('Wi-Fi runtime readiness')
@allure.title('Verify an existing Wi-Fi link has a global IPv4 address')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Wi-Fi',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network', 'Wi-Fi'),
    interfaces=('CLI', 'Wi-Fi'),
    release_lanes=('Smoke', 'Regression'),
    criticality='High',
)
def test_existing_wifi_link_is_ready(devices, reporting):
    interfaces = [item for item in devices['net'] if item['phy80211']]
    with reporting.step('Verify a Wi-Fi interface is up with carrier'):
        reporting.attach_json('Current Wi-Fi interfaces', interfaces)
        connected = [item for item in interfaces if item['operstate'] == 'up' and item['carrier'] == '1']
        assert connected, 'No existing Wi-Fi association'
    with reporting.step('Verify the associated interface has a global IPv4 address'):
        addresses = [address['local'] for item in connected for address in item['addresses']
                     if address['family'] == 'inet' and address['scope'] == 'global']
        assert addresses, 'Connected Wi-Fi has no global IPv4 address'
        assert all(not ipaddress.ip_address(value).is_unspecified for value in addresses)
