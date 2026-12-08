"""Measured diagnostics must survive cleanup without reconstructed test cases."""
import json
import math
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
from fone_testing.reporting.allure.inputs import EvidenceError
from tests.product.compute.selftests import SELFTESTS
from fone_testing.reporting.allure.workload_metrics import collect_measurements


class NativeMeasurements(unittest.TestCase):
    def measured(self):
        return collect_measurements(self.root, self.base / 'native')

    def test_real_metrics_and_attachments_do_not_emit_test_results(self):
        self.complete()
        result = self.measured()
        values = {m['key'].removeprefix(result['profile_id'] + '.'): m['value'] for m in result['metrics']}
        self.assertEqual(len(values), 12)
        for name, expected in {'diagnostics.i2c_recoveries': 17, 'diagnostics.battery_errors': 25,
                'cpu.bogo_ops_per_second': 990.93, 'cpu.peak_temperature_c': 85.922,
                'ufs.write_mib_s': 20, 'ufs.read_mib_s': 30, 'memory.duration_seconds': 52.67}.items():
            self.assertEqual(values[name], expected)
        self.assertTrue(all(math.isfinite(m[k]) for m in result['metrics'] for k in ('value', 'start', 'stop')))
        self.assertEqual(list((self.base / 'native').glob('*-result.json')), [])
        self.assertTrue(any(mime == 'image/svg+xml' for _, _, mime in result['attachments']))

    def test_missing_measurements_stay_missing_and_observed_zero_is_retained(self):
        self.complete()
        self.json('dut-evidence/results/memory.json', {'status': 'pass'})
        (self.root / 'dut-evidence/results/new-dmesg.log').write_text('')
        self.json('iperf-reverse.json', {'end': {'sum_received': {'bits_per_second': 940000000}}})
        result = self.measured()
        values = {m['key'].removeprefix(result['profile_id'] + '.'): m['value'] for m in result['metrics']}
        self.assertEqual(values['diagnostics.battery_errors'], 0)
        self.assertEqual(values['diagnostics.i2c_recoveries'], 0)
        self.assertNotIn('memory.duration_seconds', values)
        self.assertNotIn('diagnostics.tcp_retransmits_reverse', values)
        self.assertEqual({m['key'] for m in result['missing']},
                         {'memory.duration_seconds', 'diagnostics.tcp_retransmits_reverse'})

    def test_metric_profiles_track_workloads_but_not_run_or_build_identity(self):
        self.complete()
        first = self.measured()
        self.complete(run_id='456')
        self.json('candidate.json', {'linux': {'expect': {'BUILD_ID': '9999', 'kernel': 'new-kernel'}}})
        second = self.measured()
        self.assertEqual(first['profile_id'], second['profile_id'])
        self.complete(streams=4)
        self.assertNotEqual(first['profile_id'], self.measured()['profile_id'])
        self.complete(seconds=60)
        self.assertNotEqual(first['profile_id'], self.measured()['profile_id'])
        self.json('dut-evidence/results/cpu.json', {'argv': ['stress-ng', '--timeout', '120s']})
        with self.assertRaises(EvidenceError):
            self.measured()

    def test_early_failure_and_missing_timestamps_never_fabricate_samples(self):
        self.json('summary.json', {'status': 'failed', 'phases': []})
        result = self.measured()
        self.assertEqual(result['metrics'], [])
        self.assertEqual(len(result['missing']), 12)
        self.complete()
        path = self.root / 'summary.json'
        summary = json.loads(path.read_text())
        del summary['started_at'], summary['finished_at']
        path.write_text(json.dumps(summary))
        result = self.measured()
        self.assertEqual(result['metrics'], [])
        self.assertEqual(len(result['missing']), 12)

    def test_conflicting_workload_parameters_cannot_publish_metrics_under_the_declared_profile(self):
        from tests.product.workload_parameters import WORKLOAD_PARAMETERS
        from copy import deepcopy

        for group, key, wrong in (
            ('cpu', 'workers', 2), ('cpu', 'method', 'matrixprod'), ('cpu', 'verify', False),
            ('memory', 'memtester_mib', 64), ('memory', 'memtester_iterations', 3),
            ('memory', 'budget_seconds', 30), ('memory', 'vm_seconds', 20),
            ('memory', 'vm_workers', 4), ('memory', 'vm_total_mib', 256), ('memory', 'verify', False),
            ('storage', 'size_mib', 256), ('storage', 'verification', 'unknown'),
            ('storage', 'budget_seconds', 30), ('network', 'seconds_per_direction', 30),
            ('network', 'directions', ['forward']), ('network', 'streams', 4),
        ):
            with self.subTest(group=group, key=key):
                self.complete()
                self.json('dut-evidence/results/memory-stress.json', {'argv': [
                    'stress-ng', '--vm', '2', '--vm-bytes', '512M', '--timeout', '45s', '--verify']})
                memory = json.loads((self.root / 'dut-evidence/results/memory.json').read_text())
                self.json('dut-evidence/results/memory.json', {**memory, 'budget_seconds': 60})
                self.json('dut-evidence/results/storage.json', {'budget_seconds': 60, 'command': {
                    'argv': ['fio', '--size=134217728', '--verify=crc32c']}})
                summary = json.loads((self.root / 'summary.json').read_text())
                summary['workload_parameters'] = deepcopy(WORKLOAD_PARAMETERS)
                self.json('summary.json', summary)
                measured = self.measured()
                self.assertTrue(measured['metrics'])
                summary['workload_parameters'][group][key] = wrong
                self.json('summary.json', summary)
                with self.assertRaisesRegex(EvidenceError, group):
                    self.measured()

    def test_diagnostics_and_graph_are_sanitized_without_ingesting_raw_capture(self):
        self.complete()
        self.json('provenance.json', {'secret': 'private-literal', 'api_token': 'private-token',
            'url': 'https://example.test/?X-Amz-Credential=hidden'})
        dut = self.root / 'dut-evidence/results'
        (dut / 'cpu.log').write_text('private-literal\nAuthorization: Bearer private-bearer\n')
        (dut / 'cpu-console.rx.bin').write_text('UNREAD-RAW-UART')
        (dut / 'telemetry.csv').write_text('timestamp_utc,stage,kind,sensor,value,unit\n'
            '2026-10-15T14:00:00Z,cpu,temperature,<script>evil</script>,85000,mC\n')
        result = self.measured()
        blob = b'\n'.join(content for _, content, _ in result['attachments']).decode()
        for secret in ('private-literal', 'private-token', 'private-bearer', 'UNREAD-RAW-UART', 'X-Amz-Credential'):
            self.assertNotIn(secret, blob)
        svg = next(content for _, content, mime in result['attachments'] if mime == 'image/svg+xml')
        self.assertEqual(ET.fromstring(svg).tag, '{http://www.w3.org/2000/svg}svg')
        self.assertNotIn(b'<script>', svg)

    def test_fault_diagnostics_do_not_reconstruct_a_qualification_verdict(self):
        self.complete()
        self.json('probe-evidence.json', {'faults': [{'at': '2026-10-15T14:00:00Z',
            'event': 'fault', 'text': 'Kernel panic - not syncing'}]})
        result = self.measured()
        self.assertEqual(result['diagnostics']['critical_console_faults'], 1)
        self.assertTrue(any(name == 'Critical console fault events' for name, _, _ in result['attachments']))
        self.assertNotIn('status', result)
        self.assertEqual(list((self.base / 'native').glob('*-result.json')), [])

    def test_pre_reboot_workload_deltas_are_not_replaced_by_the_new_boot(self):
        self.complete()
        history = 'dut-evidence/results/history/final-check-123'
        self.json(history + '/final-check.json', {'status': 'pass', 'dmesg_scope': 'since_baseline',
            'network_counters': {'delta': {'end0': {'rx_dropped': 8}}}})
        (self.root / history / 'new-dmesg.log').write_text('SDA held low\n' * 2)
        result = self.measured()
        values = {m['key'].removeprefix(result['profile_id'] + '.'): m['value'] for m in result['metrics']}
        self.assertEqual(values['diagnostics.i2c_recoveries'], 2)
        self.assertEqual(values['diagnostics.rx_drops'], 8)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'input'
        self.root.mkdir()

    def json(self, name, value, root=None):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def complete(self, seconds=120, run_id='123', root=None, streams=2):
        root = root or self.root
        self.json('summary.json', {'status': 'passed', 'started_at': 1792072502,
            'finished_at': 1792073163, 'github_run_id': run_id,
            'workload_parameters': {'cpu': {'seconds': seconds, 'workers': 'all', 'method': 'all', 'verify': True},
                                    'network': {'streams': streams}},
            'phases': [{'name': name, 'status': 'passed', 'seconds': seconds if name == 'cpu-stress' else 1}
                       for name in ('cpu-stress', 'memory-integrity', 'post-stress-health')]}, root)
        self.json('candidate.json', {'linux': {'expect': {'BUILD_ID': '1228', 'kernel': 'test-kernel', 'profile': 'Desktop'}}}, root)
        self.json('run-origin.json', {'run_id': run_id, 'url': 'https://github.com/example/repo/actions/runs/' + run_id}, root)
        for name in ('baseline', 'cpu', 'memory', 'storage', 'selftests', 'final-check'):
            self.json('dut-evidence/results/' + name + '.json', {'status': 'pass'}, root)
        self.json('dut-evidence/results/cpu.json', {'status': 'pass', 'duration_seconds': seconds + .25,
            'argv': ['stress-ng', '--cpu', '0', '--cpu-method', 'all', '--timeout', str(seconds) + 's', '--verify']}, root)
        self.json('dut-evidence/results/memory.json', {'status': 'pass', 'duration_seconds': 52.67,
            'argv': ['memtester', '16M', '1']}, root)
        self.json('dut-evidence/results/storage.json', {'status': 'pass', 'verification': {
            'written_bytes': 134217728, 'verified_bytes': 134217728, 'job': {
                'write': {'bw_bytes': 20971520}, 'read': {'bw_bytes': 31457280}}}}, root)
        self.json('dut-evidence/results/selftests.json', {'status': 'pass', 'tests': [
            {'test': name, 'returncode': 0, 'duration_seconds': .1, 'tap': {
             'cases': 0 if name.startswith('rseq') else 4, 'failed': 0, 'skipped': 0}}
            for name in SELFTESTS]}, root)
        self.json('dut-evidence/results/final-check.json', {'status': 'pass', 'dmesg_scope': 'since_baseline',
            'network_counters': {'delta': {'end0': {'rx_dropped': 89, 'rx_errors': 0}}}}, root)
        for direction in ('forward', 'reverse'):
            self.json('iperf-' + direction + '.json', {'start': {'test_start': {'duration': 60, 'num_streams': streams}}, 'end': {
                'sum_received': {'bits_per_second': 940000000, 'seconds': 60},
                'sum_sent': {'retransmits': 7}}}, root)
        for checkpoint in ('before', 'after-stress', 'after-reboot'):
            (root / (checkpoint + '-devices.xml')).write_text('<testsuites><testsuite>' + ''.join(
                f'<testcase classname="actual.devices" name="test_device_{index}" time="0.001"/>'
                for index in range(21)) + '</testsuite></testsuites>')
        dut = root / 'dut-evidence/results'
        (dut / 'cpu.log').write_text('stress-ng: metrc: [1] cpu 1000 120.0 200.0 0.1 990.93 500.0\n')
        (dut / 'new-dmesg.log').write_text('rk3x-i2c: SDA held low\n' * 17 +
            'bq27xxx-battery 2-0055: error reading current\n' * 15 +
            'power_supply bq28z620-0: driver failed to report status property: -6\n' * 10)
        (dut / 'telemetry.csv').write_text('timestamp_utc,stage,kind,sensor,value,unit\n'
            '2026-10-15T14:00:00Z,cpu,temperature,bigcore,85922,mC\n'
            '2026-10-15T14:00:05Z,cpu,temperature,bigcore,84999,mC\n')
