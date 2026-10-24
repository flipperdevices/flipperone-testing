"""Shared inventory and smoke preparation; integration keeps its phase controller."""
from types import SimpleNamespace

import pytest

from .prepared import PreparedDut, smoke_state


def pytest_addoption(parser):
    group = parser.getgroup('system-smoke')
    group.addoption('--system-output', default='test-results')
    group.addoption('--mcu-state', choices=('mcu', 'mcu-standalone'), default='mcu')


def pytest_configure(config):
    config.addinivalue_line('markers', 'fo_component(name): product smoke component (linux or mcu)')


@pytest.fixture(scope='module')
def suite(request, reporting):
    marker = request.node.get_closest_marker('fo_component')
    if marker is None or len(marker.args) != 1:
        pytest.fail('Smoke tests must declare one fo_component')
    component = marker.args[0]
    controller = PreparedDut(SimpleNamespace(output=request.config.getoption('--system-output'),
                                             started_at=None, timeout_seconds=600))
    controller.reporting = reporting
    state = smoke_state(component, request.config.getoption('--mcu-state'))
    with reporting.step('Prepare ' + component + ' smoke state: ' + state):
        controller.prepare(component, state)
    return controller


@pytest.fixture
def dut(suite):
    """Product components composed over the suite's one prepared lease."""
    return suite.dut


@pytest.fixture
def devices(request, suite, dut):
    """One inventory per controller/checkpoint for Linux and integration alike."""
    marker = request.node.get_closest_marker('fo_checkpoint')
    checkpoint = marker.args[0] if marker else request.config.getoption('--fo-checkpoint')
    if not hasattr(suite, '_device_inventories'):
        suite._device_inventories = {}
    if checkpoint not in suite._device_inventories:
        suite._device_inventories[checkpoint] = dut.hardware.snapshot(checkpoint)
    return suite._device_inventories[checkpoint]


@pytest.fixture
def wifi_aps(reporting):
    """Exclusive temporary AP controller; router TTL survives a killed job."""
    from .wifi import MikroTik, SSHTransport
    with MikroTik(SSHTransport.from_environment(), register_secret=reporting.register_secret,
                  reporting=reporting) as router:
        yield router


@pytest.fixture
def wifi_client(dut):
    """Convenience fixture for the shared Wi-Fi component."""
    return dut.wifi
