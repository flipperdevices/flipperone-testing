"""Existing ordered qualification and prerequisite completion policy."""
import os
import time
import pytest
from fone_testing.runtime.errors import Failure, ConnectionLost, LoadMonitoringFailed
from fone_testing.runtime.artifacts import write_json
from fone_testing.execution.profiles import REQUIRED_PHASES


EXPECTED_COUNTS = {
    'tools-preflight': 1, 'install-candidate': 2, 'mcu-standalone': 14, 'mcu-runtime': 11,
    'smoke-and-tools': 65, 'cpu-stress': 1, 'memory-integrity': 1, 'ufs-file-integrity': 1,
    'ethernet-bidirectional': 2, 'wifi-connectivity': 8, 'kernel-selftests': 4,
    'post-stress-health': 65, 'planned-reboot': 66, 'mcu-after-reboot': 10,
}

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
            'source': 'workflow setup-wifi' if 'FONE_NIGHTLY_WIFI_OUTCOME' in os.environ else 'existing lease',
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
