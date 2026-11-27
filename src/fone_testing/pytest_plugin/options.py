"""Host pytest options for existing smoke execution contracts."""
import pytest

def pytest_addoption(parser):
    group = parser.getgroup('system-smoke')
    group.addoption('--system-output', default='test-results')
    group.addoption('--system-timeout-seconds', type=int, default=600,
                    help='Total managed smoke/feature run budget; profile/update scenarios need an explicit larger budget')
    group.addoption('--expected-product-profile', help='Expected booted profile name, such as Desktop')
    group.addoption('--network-links-config', help='JSON topology for reserved USB NCM / Router AP data peers')
    group.addoption('--mcu-state', choices=('mcu', 'mcu-standalone'), default='mcu')
    group.addoption('--mcu-recovery-manifest', help='Pinned local artifacts for the explicit MCU recovery tests')
    group.addoption('--dut-host', help='Direct SSH IPv4/IPv6 address for baseline or user-update tests')
    group.addoption('--dut-user', default='user', help='Direct DUT SSH username')
    group.addoption('--dut-port', type=int, default=22, help='Direct DUT SSH port')
    group.addoption('--dut-identity', help='OpenSSH identity file for direct key authentication')
    group.addoption('--user-update-source-build', help='Rootfs build of the latest release for the user-update source')
    group.addoption('--user-update-target-build', help='Newer published rootfs build for the live user update tests')


def pytest_configure(config):
    if config.getoption('--system-timeout-seconds') <= 0:
        raise pytest.UsageError('--system-timeout-seconds must be positive')
    config.addinivalue_line('markers', 'fone_platform(name): smoke preparation platform (linux or mcu)')
    config.addinivalue_line('markers', 'device_baseline: read-only baseline on the current Linux runtime')
    config.addinivalue_line('markers', 'user_update: live profile update and reboot with restoration of the original root')
    config.addinivalue_line('markers', 'mcu_recovery: explicit MCU recovery with flash writes and baseline restoration')


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if not config.option.collectonly and any(item.get_closest_marker('mcu_recovery') for item in items):
        if not all(item.get_closest_marker('mcu_recovery') for item in items):
            raise pytest.UsageError('Run MCU recovery tests separately from runtime continuity checks')
        if config.getoption('--mcu-state') != 'mcu-standalone':
            raise pytest.UsageError('MCU recovery tests require --mcu-state mcu-standalone')
        if not config.getoption('--mcu-recovery-manifest'):
            raise pytest.UsageError('MCU recovery tests require --mcu-recovery-manifest')
    if config.getoption('--dut-host') and any(
            not (item.get_closest_marker('device_baseline') or item.get_closest_marker('user_update')) for item in items):
        raise pytest.UsageError('Direct DUT access requires device_baseline or user_update tests; other profiles use fo-lab')
    if (not config.option.collectonly and not getattr(config, '_fone_profile', None)
            and not config.getoption('--expected-product-profile')):
        for item in items:
            if (item.nodeid.startswith('tests/product/profiles/test_catalog.py::')
                    and item.originalname == 'test_booted_profile_matches_root'):
                raise pytest.UsageError(f'{item.nodeid}: Profile behavior requires --expected-product-profile')
