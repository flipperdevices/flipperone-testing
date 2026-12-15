"""REST connection and temporary Wi-Fi resources for product tests."""
import base64
from contextlib import ExitStack
import os
import ssl
from uuid import uuid4

import pytest

from fone_testing.platforms.linux.wifi import WifiNetwork
from fone_testing.infrastructure.equipment.mikrotik.wifi import (
    RADIOS, TEST_BRIDGE, TEST_GATEWAY, TEST_SUBNET, WifiRouter,
)
from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.runtime.errors import Failure


@pytest.fixture(scope='session')
def wifi_router():
    names = ('FONE_WIFI_URL', 'FONE_WIFI_USER', 'FONE_WIFI_PASSWORD')
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise Failure('Wi-Fi test infrastructure is required: missing ' + ', '.join(missing))
    url, username, password = (os.environ[name] for name in names)
    ca_b64 = os.getenv('FONE_WIFI_CA_B64')
    verify = ssl.create_default_context(cadata=base64.b64decode(ca_b64, validate=True).decode()) if ca_b64 else True
    with MikroTik(url, username=username, password=password, verify=verify) as router, router.leased():
        yield router


@pytest.fixture
def wifi_ap(wifi_router, reporting):
    """Create a virtual AP on the test bridge and register its teardown."""
    def create(label, *, passphrase, band='2ghz', security='wpa2', hidden=False):
        nonce = uuid4().hex
        name, ssid = f'fo-wifi-rest-{nonce[:12]}', f'FONE-{nonce[:8]}-{label}'
        if passphrase:
            reporting.register_secret(passphrase)
        with reporting.step('Create a temporary Wi-Fi access point'):
            ap = resources.enter_context(wifi_router.create_access_point(
                name=name, radio=RADIOS[band], bridge=TEST_BRIDGE, ssid=ssid,
                security=security, passphrase=passphrase, hidden=hidden,
            ))
        return ap.id, WifiNetwork(ssid, security, band, ap.bssid, TEST_GATEWAY, TEST_SUBNET,
                                  passphrase=passphrase, hidden=hidden)
    with ExitStack() as resources:
        yield create


@pytest.fixture
def wifi_peer(wifi_router, reporting):
    """Run the router side of payload exchange and clean its temporary resources."""
    router = WifiRouter(wifi_router, reporting.register_secret)
    try:
        yield router
    finally:
        router.close()


@pytest.fixture
def wifi_client(dut):
    """Convenience fixture for the shared Wi-Fi component."""
    return dut.linux.wifi
