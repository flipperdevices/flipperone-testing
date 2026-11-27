"""Host pytest options for existing smoke execution contracts."""
import pytest

from fone_testing.platforms.linux.remote.profiles import Profile


def pytest_addoption(parser):
    group = parser.getgroup('system-smoke')
    group.addoption('--system-output', default='test-results')
    group.addoption('--system-timeout-seconds', type=int, default=600,
                    help='Total managed smoke/feature run budget; profile/update scenarios need an explicit larger budget')
    group.addoption('--expected-product-profile', default=Profile.DESKTOP,
                    help='Expected booted product profile name (default: %(default)s)')
    group.addoption('--network-links-config', help='JSON topology for reserved USB NCM / Router AP data peers')
    group.addoption('--linux-smoke-with', action='append', default=[], metavar='SELECTOR',
                    help='Select Linux smoke plus the given repository-relative path or pytest node ID')
    group.addoption('--mcu-state', choices=('mcu', 'mcu-standalone'), default='mcu')
    group.addoption('--mcu-recovery-manifest', help='Pinned local inputs for the MCU recovery tests')
    group.addoption('--dut-host', help='Direct SSH IPv4/IPv6 address for tests on the current Linux runtime')
    group.addoption('--dut-user', default='user', help='Direct DUT SSH username')
    group.addoption('--dut-port', type=int, default=22, help='Direct DUT SSH port')
    group.addoption('--dut-identity', help='OpenSSH identity file for direct key authentication')
    group.addoption('--user-update-source-build', help='Older rootfs build for profile update tests')
    group.addoption('--user-update-target-build', help='Newer published rootfs build for profile update tests')


def pytest_configure(config):
    if config.getoption('--system-timeout-seconds') <= 0:
        raise pytest.UsageError('--system-timeout-seconds must be positive')
    config.addinivalue_line('markers', 'fone_platform(name): smoke preparation platform (linux or mcu)')
    config.addinivalue_line('markers', 'device_baseline: read-only baseline on the current Linux runtime')
    config.addinivalue_line('markers', 'user_update: live profile update and reboot with restoration of the original root')
    config.addinivalue_line('markers', 'mcu_recovery: isolated MCU flash recovery on a qualified lease')
    config.addinivalue_line('markers', 'fone_requires_option(name): explicit option needed outside a qualification profile')


def select_linux_smoke(config, items, selectors):
    selected, deselected = [], []
    unmatched = set(selectors)
    for item in items:
        matches = {selector for selector in selectors
                   if item.nodeid == selector or item.nodeid.startswith((selector + '/', selector + '::',
                                                                         selector + '['))}
        unmatched.difference_update(matches)
        (selected if matches or item.get_closest_marker('linux_smoke') else deselected).append(item)
    if unmatched:
        raise pytest.UsageError('Linux smoke selectors matched no tests: ' + ', '.join(sorted(unmatched)))
    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    selectors = config.getoption('--linux-smoke-with')
    if selectors:
        select_linux_smoke(config, items, selectors)
    if not config.option.collectonly and not getattr(config, '_fone_profile', None):
        recovery = [item for item in items if item.get_closest_marker('mcu_recovery')]
        if recovery:
            if len(recovery) != len(items):
                raise pytest.UsageError('Run MCU recovery tests separately from other tests')
            if config.getoption('--mcu-state') != 'mcu-standalone':
                raise pytest.UsageError('MCU recovery tests require --mcu-state mcu-standalone')
        for item in items:
            for requirement in item.iter_markers('fone_requires_option'):
                option, = requirement.args
                if not config.getoption(option):
                    raise pytest.UsageError(f'{item.nodeid}: requires {option}')
