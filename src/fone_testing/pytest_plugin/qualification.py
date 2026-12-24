"""Pytest lifecycle adapter for the qualification controller."""
from __future__ import annotations
from pathlib import Path
import signal
from types import SimpleNamespace
import pytest
from fone_testing.execution.qualification import Suite
from fone_testing.execution.profiles import MCU_PROFILES
from fone_testing.pytest_plugin.qualification_state import NightlyState, accepted
from fone_testing.runtime.errors import Failure
from fone_testing.pytest_plugin.crashes import guard_case, quarantine_reason


def pytest_addoption(parser):
    group = parser.getgroup('nightly')
    group.addoption('--nightly-candidate-dir', default=None)
    group.addoption('--nightly-prepared-dir', default=None)
    group.addoption('--nightly-tools-dir', default='workload-tools')
    group.addoption('--nightly-output', default='test-results')
    group.addoption('--nightly-started-at', type=float)
    group.addoption('--nightly-timeout-seconds', type=int, help='Run budget; defaults belong to the selected test profile')


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item):
    state = getattr(item.config, '_nightly_state', None)
    if state is not None:
        # Admission happens after resource setup, immediately before the body.
        state.ensure_budget(item)


# Outermost, so the report already carries pytest's verdict on an expected failure.
@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    state = getattr(item.config, '_nightly_state', None)
    if state is not None:
        report = outcome.get_result()
        state.record(item, report, call.excinfo.value if call.excinfo else None)
        if report.when == 'teardown' and not state.halted:
            row = state.checks.get(item.nodeid, {})
            if state.suite.resources.interrupted:
                state.halted = 'Run interrupted during ' + item.nodeid
            elif item.get_closest_marker('fone_stop_on_failure') and (not row or not accepted(row)):
                state.halted = 'Required preparation failed: ' + item.nodeid


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session):
    state = getattr(session.config, '_nightly_state', None)
    if state is not None:
        state.finish()
        # Recovery runs after the final phase closes and may leave every case accepted.
        reason = quarantine_reason(state.suite.resources)
        if reason:
            state.suite.results.append({'name': 'dut-quarantine', 'status': 'failed', 'seconds': 0,
                                        'error': reason})
        # Collection also finalizes interrupted sessions. Only hand off after
        # all teardown and crash checks, allowing ordinary product failures.
        state.suite.handover_ready = (
            state.suite.finalized and not state.halted and not reason
            and session.exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED)
        )
        state.suite.save_summary()
        native_dir = getattr(session.config.option, 'allure_report_dir', None)
        if native_dir and state.suite.profile not in MCU_PROFILES:
            from fone_testing.reporting.allure.workload_metrics import export_measurements, write_run_diagnostics
            try:
                export_measurements(state.suite.resources.output, Path(native_dir),
                                    session.config._fone_reporting.sanitizer)
            except Exception as error:
                state.suite.results.append({'name': 'measurements', 'status': 'failed', 'seconds': 0,
                                            'error': str(error)})
                state.suite.save_summary()
                # The canonical summary has the final failed outcome. Publish
                # only that compact diagnostic when the full export failed.
                write_run_diagnostics(state.suite.resources.output,
                    [('Run summary', (state.suite.resources.output / 'summary.json').read_bytes(), 'application/json')],
                    session.config._fone_reporting.sanitizer)
        # Set the run outcome after all testcase teardown reports are recorded.
        if session.exitstatus == pytest.ExitCode.OK and not state.suite.complete():
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            print('Qualification completion/evidence gate failed; see summary.json and native-checks.json', flush=True)


@pytest.fixture(scope='session')
def nightly(request, reporting):
    candidate = request.config.getoption('--nightly-candidate-dir')
    if not candidate:
        pytest.fail('--nightly-candidate-dir is required; nightly tests never select or install an implicit image')
    timeout = request.config.getoption('--nightly-timeout-seconds')
    if timeout is None or timeout <= 0:
        pytest.fail('The qualification profile must supply a positive --nightly-timeout-seconds')
    args = SimpleNamespace(candidate_dir=candidate, profile=request.config.getoption('--fone-profile'),
        tools_dir=request.config.getoption('--nightly-tools-dir'),
        output=request.config.getoption('--nightly-output'),
        prepared_dir=request.config.getoption('--nightly-prepared-dir'),
        started_at=request.config.getoption('--nightly-started-at'),
        timeout_seconds=timeout)
    suite = Suite(args, plan=request.config._fone_plan,
                  admission_budgets={selection.phase: selection.minimum_remaining_seconds
                      for selection in request.config._fone_profile if selection.minimum_remaining_seconds},
                  workload_parameters=getattr(request.config, '_fone_workload_parameters', None),
                  workload_profile=request.config.getoption('--fone-workload-profile'))
    suite.resources.reporting = reporting
    state = NightlyState(suite)
    request.config._nightly_state = state
    state.save_checks()
    previous = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, _frame):
        state.halted = f'Run interrupted by signal {signum}'
        raise Failure(state.halted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        with reporting.step('Load the selected candidate and its provenance'):
            suite.load_candidate()
        yield state
    finally:
        try:
            state.finish()
            with reporting.step('Collect bounded workload and console evidence'):
                suite.collect()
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
    guard_case(request, nightly.suite, request.getfixturevalue('after_teardown'))
    nightly.begin(request.node)
