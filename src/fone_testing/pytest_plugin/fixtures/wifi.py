"""REST connection and temporary Wi-Fi resources for product tests."""
import base64
import os
import ssl
from uuid import uuid4

import pytest

from fone_testing.domains.networking.wifi.client import WifiNetwork
from fone_testing.infrastructure.equipment.mikrotik.rest import MikroTik
from fone_testing.runtime.errors import Failure


AP_MENU = '/interface/wifi'
TEST_GATEWAY = '172.31.250.1'
TEST_SUBNET = '172.31.250.0/24'
RADIOS = {'2ghz': 'wifi2', '5ghz': 'wifi1'}
SECURITY = {'open': ('', 'disabled'), 'wpa2': ('wpa2-psk', 'allowed'), 'wpa3': ('wpa3-psk', 'required')}


@pytest.fixture
def wifi_router():
    names = ('FONE_WIFI_URL', 'FONE_WIFI_USER', 'FONE_WIFI_PASSWORD')
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise Failure('Wi-Fi test infrastructure is required: missing ' + ', '.join(missing))
    url, username, password = (os.environ[name] for name in names)
    ca_b64 = os.getenv('FONE_WIFI_CA_B64')
    verify = ssl.create_default_context(cadata=base64.b64decode(ca_b64, validate=True).decode()) if ca_b64 else True
    with MikroTik(url, username=username, password=password, verify=verify) as router:
        yield router


def remove_test_ap(router, name, comment):
    records = router.get(AP_MENU, params={'name': name, '.proplist': '.id,name,comment'})
    for record in records:
        if record['name'] == name and record.get('comment') == comment:
            router.delete(f"{AP_MENU}/{record['.id']}")


@pytest.fixture
def wifi_ap(wifi_router, reporting, request):
    """Create a virtual AP on the test bridge and register its teardown."""
    def create(label, *, band='2ghz', security='wpa2', passphrase=''):
        nonce = uuid4().hex
        name, ssid = f'fo-wifi-rest-{nonce[:12]}', f'FONE-{nonce[:8]}-{label}'
        comment = f'fo-system-testing/rest/{nonce}'
        auth, pmf = SECURITY[security]
        if passphrase:
            reporting.register_secret(passphrase)
        # Register before PUT so teardown can find an AP even if its reply was lost.
        request.addfinalizer(lambda: remove_test_ap(wifi_router, name, comment))
        with reporting.step('Create a temporary Wi-Fi access point'):
            record = wifi_router.create(AP_MENU, {
                'name': name, 'comment': comment, 'master-interface': RADIOS[band],
                'configuration.mode': 'ap', 'configuration.ssid': ssid, 'configuration.hide-ssid': False,
                'security.authentication-types': auth, 'security.management-protection': pmf,
                'security.passphrase': passphrase, 'security.encryption': 'ccmp',
                'security.wps': 'disable', 'security.ft': False, 'security.ft-over-ds': False,
                'datapath.bridge': 'fo-wifi-test', 'datapath.client-isolation': True, 'disabled': False,
            })
            path = f"{AP_MENU}/{record['.id']}"
            observed = wifi_router.get(path, params={'.proplist': 'configuration.ssid,mac-address'})
            if observed.get('configuration.ssid') != ssid or not observed.get('mac-address'):
                raise Failure('The router did not confirm the new Wi-Fi interface')
        return path, WifiNetwork(ssid, security, band, observed['mac-address'].lower(),
                                 TEST_GATEWAY, TEST_SUBNET, passphrase=passphrase)
    return create


@pytest.fixture
def wifi_aps(reporting):
    """Exclusive MikroTik controller; router TTL survives a killed job."""
    from fone_testing.infrastructure.equipment.mikrotik import MikroTik, SSHTransport
    with MikroTik(SSHTransport.from_environment(), register_secret=reporting.register_secret,
                  reporting=reporting) as router:
        yield router


@pytest.fixture
def wifi_client(dut):
    """Convenience fixture for the shared Wi-Fi component."""
    return dut.wifi
