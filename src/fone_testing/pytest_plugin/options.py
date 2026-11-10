"""Host pytest options for existing smoke execution contracts."""
import json
from pathlib import Path

import pytest

def pytest_addoption(parser):
    group = parser.getgroup('system-smoke')
    group.addoption('--system-output', default='test-results')
    group.addoption('--system-timeout-seconds', type=int, default=600,
                    help='Total managed smoke/feature run budget; profile/update scenarios need an explicit larger budget')
    group.addoption('--forwarding-config', help='Topology JSON for independent Ethernet and Wi-Fi peers')
    group.addoption('--expected-product-profile', help='Expected booted profile name, such as Desktop')
    group.addoption('--network-links-config', help='JSON topology for reserved USB NCM / Router AP data peers')
    group.addoption('--mcu-state', choices=('mcu', 'mcu-standalone'), default='mcu')
    group.addoption('--dut-host', help='Direct SSH IPv4/IPv6 address for the device baseline')
    group.addoption('--dut-user', default='user', help='Direct DUT SSH username')
    group.addoption('--dut-port', type=int, default=22, help='Direct DUT SSH port')
    group.addoption('--dut-identity', help='OpenSSH identity file for direct key authentication')


def pytest_configure(config):
    if config.getoption('--system-timeout-seconds') <= 0:
        raise pytest.UsageError('--system-timeout-seconds must be positive')
    config.addinivalue_line('markers', 'fone_platform(name): smoke preparation platform (linux or mcu)')
    config.addinivalue_line('markers', 'device_baseline: read-only baseline on the current Linux runtime')


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if config.getoption('--dut-host') and any(not item.get_closest_marker('device_baseline') for item in items):
        raise pytest.UsageError('Direct DUT access requires -m device_baseline; other profiles use fo-lab')
    if config.option.collectonly:
        return
    for item in items:
        path = Path(item.path).as_posix()
        try:
            if '/tests/product/networking/forwarding/' in path:
                from fone_testing.domains.networking.forwarding.operations import configuration
                selected = config.getoption('--forwarding-config')
                if not selected:
                    raise ValueError('Forwarding tests require --forwarding-config with two independent endpoints')
                configuration(json.loads(Path(selected).read_text()))
            if ('/tests/product/profiles/' in path and item.originalname == 'test_booted_profile_matches_root'
                    and not config.getoption('--expected-product-profile')):
                raise ValueError('Profile behavior requires --expected-product-profile')
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise pytest.UsageError(f'{item.nodeid}: {error}') from None
