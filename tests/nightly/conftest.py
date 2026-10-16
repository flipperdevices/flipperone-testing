"""One lease, ordered atomic checks, and unconditional bounded evidence collection."""
from __future__ import annotations

from pathlib import Path
import signal
from types import SimpleNamespace

import pytest

from nightly.run import Failure, REQUIRED_PHASES, Suite, complete, write_json


EXPECTED_COUNTS = {
    'tools-preflight': 1, 'install-candidate': 2, 'smoke-and-tools': 24,
    'mcu-runtime': 5, 'mcu-after-reboot': 5, 'cpu-stress': 1, 'memory-integrity': 1, 'ufs-file-integrity': 1,
    'ethernet-bidirectional': 2, 'kernel-selftests': 4,
    'post-stress-health': 23, 'planned-reboot': 24,
}


def pytest_addoption(parser):
    group = parser.getgroup('nightly')
    group.addoption('--nightly-candidate-dir', default=None)
    group.addoption('--nightly-tools-dir', default='/opt/nightly-tools')
    group.addoption('--nightly-output', default='test-results')
    group.addoption('--nightly-started-at', type=float)
    group.addoption('--nightly-timeout-seconds', type=int, default=2700)


def pytest_configure(config):
    config.addinivalue_line('markers', 'nightly_phase(name): strict controller completion group')


class NightlyState:
    def __init__(self, suite):
        self.suite = suite
        self.active = None
        self.context = None
        self.blocked = None
        self.interrupted = False
        self.inventories = {}
        self.checks = {}

    def begin(self, phase):
        if self.blocked:
            pytest.skip('Not run: prerequisite failed: ' + self.blocked)
        if phase != self.active:
            self.close_phase()
            if self.blocked:
                pytest.skip('Not run: prerequisite failed: ' + self.blocked)
            completed = [value['name'] for value in self.suite.results]
            if (len(completed) >= len(REQUIRED_PHASES)
                    or completed != list(REQUIRED_PHASES[:len(completed)])
                    or phase != REQUIRED_PHASES[len(completed)]):
                raise Failure('Nightly cases must run in their declared order without filtering')
            self.active = phase
            self.context = self.suite.phase(phase)
            self.context.__enter__()

    def close_phase(self, error=None):
        if self.context is not None:
            passed = sum(row['phase'] == self.active and row['status'] == 'passed'
                         for row in self.checks.values())
            if not error and passed != EXPECTED_COUNTS[self.active]:
                error = f'{self.active}: mandatory native checks did not complete ({passed}/{EXPECTED_COUNTS[self.active]})'
            if error and not self.blocked:
                self.blocked = error
            context, self.context = self.context, None
            self.active = None
            if error:
                failure = Failure(error)
                context.__exit__(Failure, failure, None)
            else:
                context.__exit__(None, None, None)

    def record(self, item, report):
        marker = item.get_closest_marker('nightly_phase')
        if marker is None:
            return
        checkpoint = item.get_closest_marker('fo_checkpoint')
        row = self.checks.setdefault(item.nodeid, {
            'nodeid': item.nodeid, 'phase': marker.args[0],
            'checkpoint': checkpoint.args[0] if checkpoint else None,
            'started_at': report.start, 'finished_at': report.stop, 'status': 'running'})
        row['finished_at'] = report.stop
        if report.failed or report.skipped:
            row['status'] = 'failed' if report.failed else 'skipped'
            if not self.blocked:
                self.blocked = item.nodeid + (' failed' if report.failed else ' was skipped')
                self.close_phase(self.blocked)
        elif report.when == 'call':
            row['status'] = 'passed'
        self.save_checks()

    def save_checks(self):
        write_json(self.suite.output / 'native-checks.json', {
            'schema': 1, 'expected_cases': sum(EXPECTED_COUNTS.values()),
            'expected_phase_counts': EXPECTED_COUNTS, 'checks': list(self.checks.values())})

    def finish(self):
        self.close_phase('Run interrupted before all native checks completed' if self.blocked else None)
        counts = {name: sum(row['phase'] == name and row['status'] == 'passed'
                            for row in self.checks.values()) for name in REQUIRED_PHASES}
        if counts != EXPECTED_COUNTS or any(row['status'] != 'passed' for row in self.checks.values()):
            self.suite.results.append({'name': 'native-coverage', 'status': 'failed', 'seconds': 0,
                'error': 'Mandatory native checks were failed, skipped, interrupted, or filtered',
                'expected': EXPECTED_COUNTS, 'passed': counts})
        self.save_checks()


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    state = getattr(item.config, '_nightly_state', None)
    if state is not None:
        state.record(item, outcome.get_result())


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    state = getattr(session.config, '_nightly_state', None)
    if state is not None:
        state.interrupted = exitstatus == pytest.ExitCode.INTERRUPTED


@pytest.fixture(scope='session')
def nightly(request, reporting):
    candidate = request.config.getoption('--nightly-candidate-dir')
    if not candidate:
        pytest.fail('--nightly-candidate-dir is required; nightly tests never select or install an implicit image')
    args = SimpleNamespace(candidate_dir=candidate,
        tools_dir=request.config.getoption('--nightly-tools-dir'),
        output=request.config.getoption('--nightly-output'),
        started_at=request.config.getoption('--nightly-started-at'),
        timeout_seconds=request.config.getoption('--nightly-timeout-seconds'))
    suite = Suite(args)
    suite.reporting = reporting
    state = NightlyState(suite)
    request.config._nightly_state = state
    previous = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, _frame):
        state.blocked = f'Run interrupted by signal {signum}'
        raise Failure(state.blocked)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        suite.load_candidate()
        yield state
    finally:
        try:
            state.finish()
            with reporting.step('Collect bounded workload and console evidence'):
                suite.collect()
            from reporting.nightly import collect_measurements
            native_dir = getattr(request.config.option, 'allure_report_dir', None)
            if native_dir:
                measured = collect_measurements(suite.output, Path(native_dir))
                reporting.attach_json('Measurements and diagnostics', {
                    key: measured[key] for key in ('metrics', 'diagnostics', 'missing') if key in measured})
                for name, content, mime in measured.get('attachments', []):
                    reporting.attach(name, content, mime)
            if (not complete(suite.results) and not state.interrupted
                    and request.session.testsfailed == 0):
                pytest.fail('Nightly completion/evidence gate failed; see summary.json and native-checks.json')
        finally:
            signal.signal(signal.SIGTERM, previous)


@pytest.fixture(autouse=True)
def nightly_guard(request, nightly):
    phase = request.node.get_closest_marker('nightly_phase')
    if phase is None:
        pytest.fail('Every nightly check must declare its completion phase')
    nightly.begin(phase.args[0])


@pytest.fixture
def suite(nightly, nightly_guard):
    return nightly.suite


@pytest.fixture
def devices(request, nightly, suite):
    checkpoint = request.node.get_closest_marker('fo_checkpoint').args[0]
    if checkpoint not in nightly.inventories:
        nightly.inventories[checkpoint] = suite.device_inventory(checkpoint)
    return nightly.inventories[checkpoint]
