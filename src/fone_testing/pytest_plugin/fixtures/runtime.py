"""State-only preparation and shared observations for one leased DUT."""
from types import SimpleNamespace
from collections.abc import Callable, Iterator
from fone_testing.runtime.context import RunContext
from fone_testing.sdk import Dut, Lab, DeviceResources
import pytest
from fone_testing.runtime.prepared import PreparedDut, smoke_state
from fone_testing.runtime.local import LocalDut
from fone_testing.runtime.errors import ConnectionLost
from fone_testing.pytest_plugin.crashes import guard_case, quarantine_reason, record_failure

AfterTeardown = Callable[[Callable[[], None]], None]
_SMOKE_RESOURCES = pytest.StashKey[DeviceResources]()
_FINAL_CHECKS = pytest.StashKey[list[Callable[[], None]]]()


@pytest.fixture
def after_teardown(request) -> AfterTeardown:
    """Explicitly check final evidence after this case's fixture finalizers."""
    checks = request.node.stash.setdefault(_FINAL_CHECKS, [])
    return checks.append


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_teardown(item):
    outcome = yield
    for check in item.stash.get(_FINAL_CHECKS, []):
        try:
            check()
        except BaseException as error:
            if outcome.excinfo is None:
                outcome.force_exception(error)
            else:
                outcome.excinfo[1].add_note('Final evidence check also failed: ' + str(error))


@pytest.fixture(scope='session')
def _suite_controller(request, reporting) -> Iterator[RunContext]:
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
        if platform != 'linux':
            pytest.fail('Direct SSH requires the Linux runtime; MCU console access requires fo-lab')
        controller = LocalDut(SimpleNamespace(output=request.config.getoption('--system-output'),
                                              started_at=None, timeout_seconds=request.config.getoption('--system-timeout-seconds'),
                                              dut_host=host))
        controller.resources.reporting = reporting
        try:
            with reporting.step('Connect to the current Linux runtime over SSH'):
                controller.connect(host, request.config.getoption('--dut-user'),
                                   request.config.getoption('--dut-port'),
                                   request.config.getoption('--dut-identity'))
            request.session.stash[_SMOKE_RESOURCES] = controller.resources
            yield controller
        finally:
            controller.close()
        return
    controller = PreparedDut(SimpleNamespace(output=request.config.getoption('--system-output'),
                                             started_at=None, timeout_seconds=request.config.getoption('--system-timeout-seconds')))
    controller.resources.reporting = reporting
    state = smoke_state(platform, request.config.getoption('--mcu-state'))
    controller._smoke_preparation = (platform, state)
    request.session.stash[_SMOKE_RESOURCES] = controller.resources
    yield controller


def pytest_sessionfinish(session):
    # An expected crash can mask a failed recovery even on the last smoke case.
    reason = quarantine_reason(session.stash.get(_SMOKE_RESOURCES, None))
    if reason and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        print(reason, flush=True)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    # Session fixtures such as wifi_router can run before the suite fixture.
    state = getattr(item.config, '_nightly_state', None)
    resources = state.suite.resources if state else item.session.stash.get(_SMOKE_RESOURCES, None)
    reason = (state.halted if state else None) or quarantine_reason(resources)
    if reason:
        if state:
            state.halted = reason
            state.blocked_cases[item.nodeid] = {'run': reason}
        pytest.skip(reason)


@pytest.fixture
def suite(_suite_controller: RunContext, reporting, request, after_teardown) -> RunContext:
    """Share successful preparation, never pytest's cached setup exception."""
    controller = _suite_controller
    if getattr(controller.resources, 'interrupted', False):
        pytest.exit('Run interrupted; refusing another DUT case', returncode=143)
    preparation = getattr(controller, '_smoke_preparation', None)
    if preparation is not None:
        guard_case(request, controller, after_teardown)
    if preparation is not None and not getattr(controller, '_smoke_prepared', False):
        platform, state = preparation
        with reporting.step('Prepare ' + platform + ' smoke state: ' + state):
            controller.prepare(platform, state)
        controller._smoke_prepared = True
    return controller


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    if outcome.get_result().failed:
        record_failure(item)
    controller = item.funcargs.get('_suite_controller')
    if (call.excinfo is not None and isinstance(call.excinfo.value, ConnectionLost)
            and controller is not None and hasattr(controller, '_smoke_preparation')):
        # A successful earlier preparation cannot vouch for a disconnected
        # transport or its old DHCP address. The next case acquires readiness
        # again; it never inherits this case's failed verdict or stale inventory.
        controller._smoke_prepared = False
        controller.resources.network = None
        controller._device_inventories = {}


@pytest.fixture
def dut(suite: RunContext) -> Dut:
    """Product components composed over the suite's one prepared lease."""
    return suite.dut


@pytest.fixture
def lab(suite: RunContext) -> Lab:
    """The leased bench, independent of the product clients."""
    return suite.lab


@pytest.fixture
def environment(suite: RunContext) -> DeviceResources:
    """Connections, output, budget and reporting for this run."""
    return suite.resources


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
        suite._device_inventories[checkpoint] = dut.linux.hardware.snapshot(checkpoint)
    return suite._device_inventories[checkpoint]


@pytest.fixture
def host_usb_devices(devices, reporting):
    """Read host devices for the bound DUT products, excluding unrelated probes."""
    from fone_testing.infrastructure.transports.usb import devices as usb_devices
    with reporting.step('Enumerate Flipper One USB devices on the host'):
        products = {str(item['product']).lower().removeprefix('0x') for item in devices['usb_gadgets']
                    if str(item['vendor']).lower() == '0x37c1' and item.get('udc')}
        observed = [row for product in sorted(products) for row in usb_devices('37c1', product)]
        reporting.attach_json('Host USB devices', observed)
    return observed
