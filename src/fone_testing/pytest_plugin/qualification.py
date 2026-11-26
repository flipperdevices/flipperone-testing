"""Pytest lifecycle adapter for the qualification controller."""
from __future__ import annotations
from pathlib import Path
import signal
from types import SimpleNamespace
import pytest
from fone_testing.execution.qualification import Suite
from fone_testing.execution.profiles import MCU_PROFILES, QUALIFICATION_SECONDS, expected_profile_counts
from fone_testing.execution.qualification_state import PREREQUISITES, NightlyState, prerequisites
from fone_testing.runtime.errors import Failure


def pytest_addoption(parser):
    group = parser.getgroup('nightly')
    group.addoption('--nightly-candidate-dir', default=None)
    group.addoption('--nightly-prepared-dir', default=None)
    group.addoption('--nightly-tools-dir', default='workload-tools')
    group.addoption('--nightly-output', default='test-results')
    group.addoption('--nightly-started-at', type=float)
    group.addoption('--nightly-timeout-seconds', type=int, default=QUALIFICATION_SECONDS)


def pytest_configure(config):
    config.addinivalue_line('markers', 'nightly_phase(name): ordered controller completion group')
    config.addinivalue_line('markers', 'nightly_requires(*names): declared resource relationships, not testcase verdict gates')
    config.addinivalue_line('markers', 'nightly_provides(*names): preparation outcomes retained for diagnostics')


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if not getattr(config, '_fone_profile', None):
        return
    phases = tuple(expected_profile_counts(config.getoption('--fone-profile')))
    providers = {}
    previous = -1
    for item in items:
        phase = item.get_closest_marker('nightly_phase')
        if phase is None:
            continue
        if len(phase.args) != 1 or phase.args[0] not in phases:
            raise pytest.UsageError('Unknown nightly phase: ' + item.nodeid)
        position = phases.index(phase.args[0])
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


# Outermost, so the report already carries pytest's verdict on an expected failure.
@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    state = getattr(item.config, '_nightly_state', None)
    if state is not None:
        report = outcome.get_result()
        state.record(item, report, call.excinfo.value if call.excinfo else None)
        if report.when == 'teardown':
            row = state.checks.get(item.nodeid, {})
            preparation = {'candidate-installed', 'mcu-written'} & set(row.get('provides', ()))
            if preparation and row.get('status') != 'passed':
                state.halted = 'Candidate preparation failed; hardware checks were not started'
                item.session.shouldfail = state.halted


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
    args = SimpleNamespace(candidate_dir=candidate, profile=request.config.getoption('--fone-profile'),
        tools_dir=request.config.getoption('--nightly-tools-dir'),
        output=request.config.getoption('--nightly-output'),
        prepared_dir=request.config.getoption('--nightly-prepared-dir'),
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
        with reporting.step('Load the selected candidate and its provenance'):
            suite.load_candidate()
        if suite.profile == 'qualification-mcu-units':
            if args.prepared_dir:
                suite.dut.firmware.reuse_preparation(args.prepared_dir)
            else:
                # A future standalone units job owns its own lease/preparation.
                suite.dut.firmware.install_candidate()
                suite.dut.firmware.verify_mcu_installation()
            suite.dut.firmware.verify_live_pair('mcu-units-start')
        elif args.prepared_dir:
            pytest.fail('--nightly-prepared-dir is only supported by the MCU units profile')
        yield state
    finally:
        try:
            state.finish()
            with reporting.step('Collect bounded workload and console evidence'):
                suite.collect()
            from fone_testing.reporting.allure.workload_metrics import collect_measurements
            native_dir = getattr(request.config.option, 'allure_report_dir', None)
            if native_dir and suite.profile not in MCU_PROFILES:
                measured = collect_measurements(suite.output, Path(native_dir))
                reporting.attach_json('Measurements and diagnostics', {
                    key: measured[key] for key in ('metrics', 'diagnostics', 'missing') if key in measured})
                for name, content, mime in measured.get('attachments', []):
                    reporting.attach(name, content, mime)
            if (not suite.complete() and not state.interrupted
                    and request.session.testsfailed == 0):
                pytest.fail('Nightly completion/evidence gate failed; see summary.json and native-checks.json')
        finally:
            signal.signal(signal.SIGTERM, previous)


@pytest.fixture(autouse=True)
def nightly_guard(request):
    if not getattr(request.config, '_fone_profile', None):
        return
    nightly = request.getfixturevalue('nightly')
    phase = request.node.get_closest_marker('nightly_phase')
    if phase is None:
        pytest.fail('Every nightly check must declare its completion phase')
    nightly.begin(request.node)
