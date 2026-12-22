"""Ordered qualification reporting, independent of earlier testcase verdicts."""
import time
import pytest
from fone_testing.runtime.errors import Failure, ConnectionLost
from fone_testing.runtime.artifacts import write_json
from fone_testing.pytest_plugin.resource_skips import UnavailableResource
# A case that ran to its verdict: it passed, or observed a reported product defect.
COMPLETED = ('passed', 'xfailed')


def accepted(row):
    return row['status'] in COMPLETED or (
        row['status'] == 'skipped' and row.get('unavailable_resource') is not None
        and row['unavailable_resource'] in row.get('optional_resources', ()))


def required_runtime(item):
    marker = item.get_closest_marker('fone_runtime')
    return marker.args[0] if marker else None


class NightlyState:
    def __init__(self, suite):
        self.suite = suite
        self.plan = suite.plan
        self.active = None
        self.context = None
        self.halted = None
        self.checks = {}
        self.blocked_cases = {}

    def begin(self, item):
        phase = item.get_closest_marker('nightly_phase').args[0]
        if phase != self.active:
            self.close_phase()
            self.active = phase
            self.context = self.suite.phase(phase)
            self.context.__enter__()
        if not self.halted and time.time() >= self.suite.resources.deadline:
            self.halted = 'Overall qualification deadline reached'
        if self.halted:
            self.blocked_cases[item.nodeid] = {'run': self.halted}
            pytest.fail('Qualification cannot execute this case: ' + self.halted)
        self.ensure_runtime(item)

    def ensure_budget(self, item):
        marker = item.get_closest_marker('fone_min_remaining')
        if marker is None:
            return
        required = marker.args[0]
        available = self.suite.resources.remaining(required)
        if available < required:
            reason = f'Insufficient overall budget: need {required}s, have {available}s remaining'
            self.blocked_cases[item.nodeid] = {'budget': reason}
            raise Failure(reason)

    def ensure_runtime(self, item):
        """Retry bounded state-only readiness when this case lacks its runtime.

        This never reflashes a candidate, resets workload evidence, or reboots a
        healthy runtime to manufacture continuity. A failed transition fails this
        case's setup; the next case gets its own opportunity to acquire readiness.
        """
        state = required_runtime(item)
        if state is None:
            return
        ctx = self.suite
        if state == 'mcu':
            # MCU UART remains usable when Linux/SSH is unavailable.
            # The product test owns its desktop expectation for this selection.
            return
        if state == 'mcu-standalone':
            ready = (ctx.resources.network is None
                     and getattr(ctx.resources, 'runtime_state', None) == 'mcu-standalone')
        else:
            ready = ctx.resources.network is not None
        if not ready:
            try:
                ctx.lab.switch_runtime(state)
            except Exception as error:
                self.blocked_cases[item.nodeid] = {'runtime': str(error)}
                raise Failure('Current case could not acquire ' + state + ' runtime: ' + str(error)) from error

    def close_phase(self, error=None):
        if self.context is not None:
            phase = self.active
            skipped = [{'nodeid': row['nodeid'], 'reason': row['skip_reason']}
                       for row in self.checks.values() if row['phase'] == self.active
                       and row['status'] == 'skipped' and accepted(row)]
            if not error and self.incomplete(self.active):
                error = f'{self.active}: mandatory native checks did not complete; see native-checks.json'
            context, self.context = self.context, None
            self.active = None
            if error:
                failure = Failure(error)
                context.__exit__(Failure, failure, None)
            else:
                context.__exit__(None, None, None)
            if skipped:
                for result in self.suite.results:
                    if result['name'] == phase:
                        result['skipped_checks'] = skipped
                self.suite.save_summary()

    def incomplete(self, phase):
        return [nodeid for nodeid in self.plan[phase]
                if nodeid not in self.checks or self.checks[nodeid]['phase'] != phase
                or not accepted(self.checks[nodeid])]

    def record(self, item, report, error=None):
        marker = item.get_closest_marker('nightly_phase')
        if marker is None:
            return
        checkpoint = item.get_closest_marker('fone_checkpoint')
        row = self.checks.setdefault(item.nodeid, {
            'nodeid': item.nodeid, 'phase': marker.args[0],
            'checkpoint': checkpoint.args[0] if checkpoint else None,
            'runtime': required_runtime(item),
            'optional_resources': [mark.args[0] for mark in item.iter_markers('fone_optional_resource')],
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
            # An expected failure ran and observed a reported product defect.
            row['status'] = 'xfailed' if hasattr(report, 'wasxfail') else 'skipped'
            if report.when == 'setup' and self.halted:
                row['skip_reason'] = self.halted
            elif report.when == 'call' and isinstance(error, UnavailableResource):
                row.update(unavailable_resource=error.resource, skip_reason=str(error))
        elif report.when == 'call' and row['status'] == 'running':
            row['status'] = 'passed'
        if item.nodeid in self.blocked_cases:
            row['blocked_by'] = self.blocked_cases[item.nodeid]
        if isinstance(error, ConnectionLost):
            # The next Linux case acquires readiness and resolves the lease again.
            self.suite.resources.network = None
        self.save_checks()

    def save_checks(self):
        write_json(self.suite.resources.output / 'native-checks.json', {
            'schema': 2, 'plan': self.plan,
            'expected_cases': sum(map(len, self.plan.values())),
            'expected_phase_counts': {phase: len(cases) for phase, cases in self.plan.items()},
            'checks': list(self.checks.values())})

    def finish(self):
        self.close_phase(self.halted)
        self.suite.results[:] = [row for row in self.suite.results if row['name'] != 'native-coverage']
        incomplete = {phase: cases for phase in self.plan if (cases := self.incomplete(phase))}
        planned = {nodeid for cases in self.plan.values() for nodeid in cases}
        unexpected = sorted(self.checks.keys() - planned)
        if incomplete or unexpected:
            self.suite.results.append({'name': 'native-coverage', 'status': 'failed', 'seconds': 0,
                'error': 'Mandatory native checks were failed, skipped, interrupted, or filtered',
                'incomplete': incomplete, 'unexpected': unexpected})
        self.save_checks()
