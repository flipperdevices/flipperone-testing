"""State-only preparation and shared observations for one leased DUT."""
from types import SimpleNamespace
import pytest
from fone_testing.runtime.prepared import PreparedDut, smoke_state
from fone_testing.runtime.local import LocalDut


@pytest.fixture(scope='session')
def suite(request, reporting):
    if getattr(request.config, '_fone_profile', None):
        yield request.getfixturevalue('nightly').suite
        return
    markers = [item.get_closest_marker('fone_platform') for item in request.session.items]
    if any(marker is None or len(marker.args) != 1 for marker in markers):
        pytest.fail('Smoke tests must declare one fone_platform')
    platforms = {marker.args[0] for marker in markers}
    if len(platforms) != 1:
        pytest.fail('Run one smoke platform per job using -m linux_smoke or an explicit MCU/Wi-Fi path')
    platform = platforms.pop()
    host = request.config.getoption('--dut-host')
    if host:
        if platform != 'linux' or any(not item.get_closest_marker('device_baseline')
                                      for item in request.session.items):
            pytest.fail('Direct DUT access supports only -m device_baseline; qualification requires fo-lab')
        controller = LocalDut(SimpleNamespace(output=request.config.getoption('--system-output'),
                                              started_at=None, timeout_seconds=600))
        controller.reporting = reporting
        try:
            with reporting.step('Connect to the current Linux runtime over SSH'):
                controller.connect(host, request.config.getoption('--dut-user'),
                                   request.config.getoption('--dut-port'),
                                   request.config.getoption('--dut-identity'))
            yield controller
        finally:
            controller.close()
        return
    controller = PreparedDut(SimpleNamespace(output=request.config.getoption('--system-output'),
                                             started_at=None, timeout_seconds=600))
    controller.reporting = reporting
    state = smoke_state(platform, request.config.getoption('--mcu-state'))
    with reporting.step('Prepare ' + platform + ' smoke state: ' + state):
        controller.prepare(platform, state)
    yield controller


@pytest.fixture
def dut(suite):
    """Product components composed over the suite's one prepared lease."""
    return suite.dut


@pytest.fixture
def checkpoint(request):
    marker = request.node.get_closest_marker('fone_checkpoint')
    return marker.args[0] if marker else request.config.getoption('--fone-checkpoint')


@pytest.fixture
def devices(suite, dut, checkpoint):
    """One inventory per controller/checkpoint for Linux and integration alike."""
    if not hasattr(suite, '_device_inventories'):
        suite._device_inventories = {}
    if checkpoint not in suite._device_inventories:
        suite._device_inventories[checkpoint] = dut.hardware.snapshot(checkpoint)
    return suite._device_inventories[checkpoint]


@pytest.fixture
def host_usb_devices(reporting):
    """Host-side enumeration restricted to the Flipper One composite device."""
    from fone_testing.infrastructure.transports.usb import devices as usb_devices
    observed = usb_devices('37c1', 'f12f')
    reporting.attach_json('Host USB devices', observed)
    return observed
