"""One lease, ordered atomic checks, and unconditional bounded evidence collection."""
from __future__ import annotations

from pathlib import Path
import os
import signal
import time
from types import SimpleNamespace

import pytest

from nightly.run import Failure, REQUIRED_PHASES, Suite, complete, write_json
from system_tests.errors import ConnectionLost, LoadMonitoringFailed


EXPECTED_COUNTS = {
    'tools-preflight': 1, 'install-candidate': 2, 'mcu-runtime': 6,
    'smoke-and-tools': 23, 'cpu-stress': 1, 'memory-integrity': 1, 'ufs-file-integrity': 1,
    'ethernet-bidirectional': 2, 'wifi-connectivity': 8, 'kernel-selftests': 4,
    'post-stress-health': 23, 'planned-reboot': 24, 'mcu-after-reboot': 5,
}

PREREQUISITES = {
    'candidate-installed', 'mcu-written', 'candidate-ready', 'linux-online',
    'linux-baseline', 'workload-bundle', 'workload-baseline', 'workloads-safe',
    'mcu-uptime', 'linux-rebooted', 'wifi-control',
}


def prerequisites(item, marker):
    return sorted({name for mark in item.iter_markers(marker) for name in mark.args})


def pytest_addoption(parser):
    group = parser.getgroup('nightly')
    group.addoption('--nightly-candidate-dir', default=None)
    group.addoption('--nightly-tools-dir', default='tools')
    group.addoption('--nightly-output', default='test-results')
    group.addoption('--nightly-started-at', type=float)
    group.addoption('--nightly-timeout-seconds', type=int, default=2700)


def pytest_configure(config):
    config.addinivalue_line('markers', 'nightly_phase(name): ordered controller completion group')
    config.addinivalue_line('markers', 'nightly_requires(*names): prerequisites needed by this check')
    config.addinivalue_line('markers', 'nightly_provides(*names): prerequisites published after successful teardown')


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    providers = {}
    previous = -1
    for item in items:
        phase = item.get_closest_marker('nightly_phase')
        if phase is None:
            continue
        if len(phase.args) != 1 or phase.args[0] not in REQUIRED_PHASES:
            raise pytest.UsageError('Unknown nightly phase: ' + item.nodeid)
        position = REQUIRED_PHASES.index(phase.args[0])
        if position < previous:
            raise pytest.UsageError('Nightly phases must remain in their declared order')
        previous = position
        for marker in ('nightly_requires', 'nightly_provides'):
            for mark in item.iter_markers(marker):
                if not mark.args or any(not isinstance(name, str) or name not in PREREQUISITES for name in mark.args):
                    raise pytest.UsageError('Invalid ' + marker + ': ' + item.nodeid)
        for name in prerequisites(item, 'nightly_provides'):
            if name in providers or name == 'wifi-control':
                raise pytest.UsageError('Duplicate nightly prerequisite provider: ' + name)
            providers[name] = item.nodeid


class NightlyState:
    def __init__(self, suite):
        self.suite = suite
        self.active = None
        self.context = None
        self.halted = None
        self.interrupted = False
        self.checks = {}
        self.blocked_cases = {}
        self.prerequisites = {}
        wifi = os.getenv('FO_NIGHTLY_WIFI_OUTCOME', 'success')
        self.prerequisites['wifi-control'] = {
            'status': 'passed' if wifi == 'success' else 'failed',
            'source': 'workflow setup-wifi' if 'FO_NIGHTLY_WIFI_OUTCOME' in os.environ else 'existing lease',
            'reason': 'Wi-Fi controller preparation: ' + wifi,
        }

    def begin(self, item):
        phase = item.get_closest_marker('nightly_phase').args[0]
        if phase != self.active:
            self.close_phase()
            self.active = phase
            self.context = self.suite.phase(phase)
            self.context.__enter__()
        if not self.halted and time.time() >= self.suite.deadline:
            self.halted = 'Overall qualification deadline reached'
        if self.halted:
            self.blocked_cases[item.nodeid] = {'run': self.halted}
            pytest.skip('Not run: ' + self.halted)
        missing = {name: self.prerequisites.get(name, {'status': 'not-run', 'reason': 'provider did not run'})
                   for name in prerequisites(item, 'nightly_requires')
                   if self.prerequisites.get(name, {}).get('status') != 'passed'}
        if missing:
            self.blocked_cases[item.nodeid] = missing
            reasons = '; '.join(name + ': ' + value['reason'] for name, value in missing.items())
            pytest.skip('Not run: prerequisite unavailable: ' + reasons)

    def close_phase(self, error=None):
        if self.context is not None:
            passed = sum(row['phase'] == self.active and row['status'] == 'passed'
                         for row in self.checks.values())
            if not error and passed != EXPECTED_COUNTS[self.active]:
                error = f'{self.active}: mandatory native checks did not complete ({passed}/{EXPECTED_COUNTS[self.active]})'
            context, self.context = self.context, None
            self.active = None
            if error:
                failure = Failure(error)
                context.__exit__(Failure, failure, None)
            else:
                context.__exit__(None, None, None)

    def record(self, item, report, error=None):
        marker = item.get_closest_marker('nightly_phase')
        if marker is None:
            return
        checkpoint = item.get_closest_marker('fo_checkpoint')
        row = self.checks.setdefault(item.nodeid, {
            'nodeid': item.nodeid, 'phase': marker.args[0],
            'checkpoint': checkpoint.args[0] if checkpoint else None,
            'requires': prerequisites(item, 'nightly_requires'),
            'provides': prerequisites(item, 'nightly_provides'),
            'started_at': report.start, 'finished_at': report.stop, 'status': 'running'})
        row['finished_at'] = report.stop
        if report.failed:
            row['status'] = 'failed'
            # The session fixture closes the final phase before pytest emits
            # the last teardown report. Preserve a late cleanup failure too.
            if self.active != row['phase']:
                for result in self.suite.results:
                    if result['name'] == row['phase']:
                        result.update(status='failed', error=item.nodeid + ': teardown failed')
        elif report.skipped and row['status'] != 'failed':
            row['status'] = 'skipped'
        elif report.when == 'call' and row['status'] == 'running':
            row['status'] = 'passed'
        if item.nodeid in self.blocked_cases:
            row['blocked_by'] = self.blocked_cases[item.nodeid]
        if isinstance(error, (ConnectionLost, LoadMonitoringFailed)):
            name = 'linux-online' if isinstance(error, ConnectionLost) else 'workloads-safe'
            self.prerequisites[name] = {'status': 'failed', 'source': item.nodeid, 'reason': str(error)}
        if report.when == 'teardown':
            for name in row['provides']:
                self.prerequisites[name] = {'status': row['status'], 'source': item.nodeid,
                    'reason': item.nodeid + ': ' + row['status']}
        self.save_checks()

    def save_checks(self):
        write_json(self.suite.output / 'native-checks.json', {
            'schema': 1, 'expected_cases': sum(EXPECTED_COUNTS.values()),
            'expected_phase_counts': EXPECTED_COUNTS, 'checks': list(self.checks.values()),
            'prerequisites': self.prerequisites})

    def finish(self):
        self.close_phase(self.halted)
        self.suite.results[:] = [row for row in self.suite.results if row['name'] != 'native-coverage']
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
        state.record(item, outcome.get_result(), call.excinfo.value if call.excinfo else None)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    state = getattr(session.config, '_nightly_state', None)
    if state is not None:
        state.interrupted = exitstatus == pytest.ExitCode.INTERRUPTED
        state.finish()
        state.suite.save_summary()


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
        state.halted = f'Run interrupted by signal {signum}'
        raise Failure(state.halted)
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
    nightly.begin(request.node)


@pytest.fixture
def suite(nightly, nightly_guard):
    return nightly.suite
