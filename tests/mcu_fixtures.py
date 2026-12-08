"""MCU expectations and observations owned by the product checks."""
from fone_testing.sdk import Dut
from dataclasses import dataclass, field
import time

import pytest

from fone_testing.runtime.errors import Failure


@dataclass(frozen=True)
class McuUptimeBaseline:
    seconds: int | None = None
    clock: float | None = None
    error: str | None = None


@dataclass
class McuObservations:
    baselines: dict[str, McuUptimeBaseline] = field(default_factory=dict)
    log_checkpoints: set[str] = field(default_factory=set)


@pytest.fixture(scope='session')
def mcu_observations():
    return McuObservations()


@pytest.fixture
def expected_mcu_identity(suite):
    return suite.candidate['mcu']['expect']


@pytest.fixture
def prepared_mcu_uid(suite):
    return suite.initial.get('report', {}).get('versions', {}).get('mcu', {}).get('rp2350_hardware_uid')


@pytest.fixture
def mcu_runtime_mode(request):
    runtime = request.node.get_closest_marker('fone_runtime')
    if runtime:
        return 'mcu-standalone' if runtime.args[0] == 'mcu-standalone' else 'linux'
    return request.config.getoption('--mcu-state')


@pytest.fixture
def mcu_continuity_window(request, checkpoint):
    if not getattr(request.config, '_fone_profile', None):
        return 'smoke'
    return 'standalone' if checkpoint == 'mcu-standalone' else 'linux'


@pytest.fixture
def record_mcu_uptime(dut: Dut, checkpoint, mcu_continuity_window, mcu_observations):
    window = mcu_continuity_window
    def record(*, label=checkpoint):
        # Invalidate this interval before reading. An interrupted or failed
        # capture must not expose an older baseline as the new observation.
        mcu_observations.baselines[window] = McuUptimeBaseline(error='Baseline capture did not complete')
        try:
            seconds = dut.mcu.uptime(checkpoint=label)
            observed = McuUptimeBaseline(seconds, time.monotonic())
        except (AssertionError, Failure, ValueError) as error:
            mcu_observations.baselines[window] = McuUptimeBaseline(error=str(error))
            raise
        mcu_observations.baselines[window] = observed
        return observed
    return record


@pytest.fixture
def begin_mcu_observations(pytestconfig, mcu_observations, record_mcu_uptime, reporting):
    """The test explicitly opens its smoke interval before accessing the MCU."""
    def begin():
        if getattr(pytestconfig, '_fone_profile', None) or 'smoke' in mcu_observations.baselines:
            return
        try:
            record_mcu_uptime(label='smoke-start')
        except (AssertionError, Failure, ValueError) as error:
            reporting.attach_text('MCU continuity baseline unavailable', str(error))
    return begin


@pytest.fixture
def mcu_log_evidence(dut: Dut, checkpoint, reporting, mcu_observations):
    """Keep one diagnostic log attempt per checkpoint, independent of verdicts."""
    attempted = mcu_observations.log_checkpoints
    if checkpoint not in attempted:
        attempted.add(checkpoint)
        try:
            dut.mcu.log(checkpoint=checkpoint)
        except (AssertionError, Failure) as error:
            reporting.attach_text('MCU log unavailable at ' + checkpoint, str(error))
