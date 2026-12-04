"""Ordered qualification reporting, independent of earlier testcase verdicts."""
import os
import time
import pytest
from fone_testing.runtime.errors import Failure, ConnectionLost, LoadMonitoringFailed
from fone_testing.runtime.artifacts import write_json
from fone_testing.execution.profiles import EXPECTED_COUNTS
from fone_testing.domains.boot import parsers as boot_parsers
from fone_testing.domains.boot.contracts import require_identity
from fone_testing.pytest_plugin.resource_skips import MissingRemovableMedia
# A case that ran to its verdict: it passed, or observed a reported product defect.
COMPLETED = ('passed', 'xfailed')


def accepted(row):
    return row['status'] in COMPLETED or (
        row['status'] == 'skipped' and row.get('unavailable_resource') == 'SD card'
        and row['phase'] == 'removable-file-integrity')


PREREQUISITES = {
    'candidate-installed', 'mcu-written', 'candidate-ready', 'linux-online',
    'linux-baseline', 'workload-bundle', 'workload-baseline', 'workloads-safe',
    'mcu-uptime', 'linux-rebooted', 'wifi-control', 'mcu-standalone-ready',
}

def prerequisites(item, marker):
    return sorted({name for mark in item.iter_markers(marker) for name in mark.args})


class NightlyState:
    def __init__(self, suite):
        self.suite = suite
        self.expected_counts = getattr(suite, 'expected_counts', EXPECTED_COUNTS)
        self.active = None
        self.context = None
        self.halted = None
        self.interrupted = False
        self.checks = {}
        self.blocked_cases = {}
        self.prerequisites = {}
        wifi = os.getenv('FONE_NIGHTLY_WIFI_OUTCOME', 'success')
        self.prerequisites['wifi-control'] = {
            'status': 'passed' if wifi == 'success' else 'failed',
            'source': 'workflow Wi-Fi REST configuration' if 'FONE_NIGHTLY_WIFI_OUTCOME' in os.environ else 'existing lease',
            'reason': 'Wi-Fi REST configuration: ' + wifi,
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
            pytest.fail('Qualification cannot execute this case: ' + self.halted)
        # Markers describe the execution plan and remain in evidence, but a
        # testcase verdict is never proof of the current resource state. In
        # particular an identity assertion, cleanup failure or disconnected SSH
        # must not suppress unrelated device checks. Operations verify their own
        # inputs (including workload baseline, boot and thermal admission).
        if phase not in ('tools-preflight', 'install-candidate'):
            self.ensure_runtime(item)
        if phase in ('functional-features', 'user-update'):
            # A successful earlier install is not evidence for this operation.
            # Re-read both identities before each feature, including after a
            # failed install or a previous helper's cleanup/transport failure.
            label = 'functional-' + item.originalname
            observed = self.suite.dut.linux.identity(label)
            require_identity(self.suite.expected, observed.as_dict())
            self.suite.dut.firmware.identity(checkpoint=label)

    def ensure_runtime(self, item):
        """Retry bounded state-only readiness when this case lacks its runtime.

        This never reflashes a candidate, resets workload evidence, or reboots a
        healthy runtime to manufacture continuity. A failed transition fails this
        case's setup; the next case gets its own opportunity to acquire readiness.
        """
        checkpoint = item.get_closest_marker('fone_checkpoint')
        standalone = checkpoint is not None and checkpoint.args[0] == 'mcu-standalone'
        # The explicit transition checks perform and report their own operation.
        name = getattr(item, 'originalname', '')
        if name in ('test_mcu_standalone_is_ready', 'test_linux_returns_after_mcu_standalone'):
            return
        ctx = self.suite
        platform = item.get_closest_marker('fone_platform')
        if not standalone and (platform is not None and platform.args == ('mcu',)):
            # MCU UART remains usable when Linux/SSH is unavailable. Its desktop
            # assertion still checks the expected CPU-running product behavior.
            ctx.desktop_parser = boot_parsers.desktop
            return
        if not standalone and 'linux-online' not in prerequisites(item, 'nightly_requires'):
            # Host USB/probe observations and MCU baseline acquisition have no
            # Linux transport dependency.
            return
        if standalone:
            ready = (ctx.network is None
                     and getattr(ctx, 'desktop_parser', None) is boot_parsers.standalone_desktop)
            state = 'mcu-standalone'
        else:
            ready = ctx.network is not None
            state = 'linux'
        if not ready:
            try:
                ctx.dut.lab.switch_runtime(state)
            except Exception as error:
                self.blocked_cases[item.nodeid] = {'runtime': str(error)}
                raise Failure('Current case could not acquire ' + state + ' runtime: ' + str(error)) from error

    def close_phase(self, error=None):
        if self.context is not None:
            phase = self.active
            passed = sum(row['phase'] == self.active and accepted(row)
                         for row in self.checks.values())
            skipped = [{'nodeid': row['nodeid'], 'reason': row['skip_reason']}
                       for row in self.checks.values() if row['phase'] == self.active
                       and row['status'] == 'skipped' and accepted(row)]
            expected = self.expected_counts[self.active]
            if not error and passed != expected:
                error = f'{self.active}: mandatory native checks did not complete ({passed}/{expected})'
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

    def record(self, item, report, error=None):
        marker = item.get_closest_marker('nightly_phase')
        if marker is None:
            return
        checkpoint = item.get_closest_marker('fone_checkpoint')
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
            # An expected failure ran and observed a reported product defect.
            row['status'] = 'xfailed' if hasattr(report, 'wasxfail') else 'skipped'
            if (report.when == 'call' and row['phase'] == 'removable-file-integrity'
                    and isinstance(error, MissingRemovableMedia)):
                row.update(unavailable_resource='SD card', skip_reason=str(error))
        elif report.when == 'call' and row['status'] == 'running':
            row['status'] = 'passed'
        if item.nodeid in self.blocked_cases:
            row['blocked_by'] = self.blocked_cases[item.nodeid]
        if isinstance(error, (ConnectionLost, LoadMonitoringFailed)):
            name = 'linux-online' if isinstance(error, ConnectionLost) else 'workloads-safe'
            self.prerequisites[name] = {'status': 'failed', 'source': item.nodeid, 'reason': str(error)}
            if isinstance(error, ConnectionLost):
                # A later testcase resolves the lease again rather than trusting
                # the address or failure verdict left by this transport attempt.
                self.suite.network = None
        if report.when == 'teardown':
            for name in row['provides']:
                self.prerequisites[name] = {'status': row['status'], 'source': item.nodeid,
                    'reason': item.nodeid + ': ' + row['status']}
        self.save_checks()

    def save_checks(self):
        write_json(self.suite.output / 'native-checks.json', {
            'schema': 1, 'expected_cases': sum(self.expected_counts.values()),
            'expected_phase_counts': self.expected_counts, 'checks': list(self.checks.values()),
            'prerequisites': self.prerequisites})

    def finish(self):
        self.close_phase(self.halted)
        self.suite.results[:] = [row for row in self.suite.results if row['name'] != 'native-coverage']
        counts = {name: sum(row['phase'] == name and accepted(row)
                            for row in self.checks.values()) for name in self.expected_counts}
        if counts != self.expected_counts or any(not accepted(row) for row in self.checks.values()):
            self.suite.results.append({'name': 'native-coverage', 'status': 'failed', 'seconds': 0,
                'error': 'Mandatory native checks were failed, skipped, interrupted, or filtered',
                'expected': self.expected_counts, 'passed': counts})
        self.save_checks()
