import io
import json
import math
from pathlib import Path
import tarfile
import tempfile
import unittest
import xml.etree.ElementTree as ET

from nightly import allure_export as allure
from nightly import report


class AllureExportTests(unittest.TestCase):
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

    def complete(self, seconds=120, run_id='123', root=None):
        root = root or self.root
        self.json('summary.json', {'status': 'passed', 'started_at': 1792072502,
            'finished_at': 1792073163, 'github_run_id': run_id,
            'workload_parameters': {'cpu': {'seconds': seconds, 'workers': 'all', 'method': 'all', 'verify': True}},
            'phases': [{'name': name, 'status': 'passed', 'seconds': seconds if name == 'cpu-stress' else 1}
                       for name, *_ in report.PHASES]}, root)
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
            for name in report.SELFTESTS]}, root)
        self.json('dut-evidence/results/final-check.json', {'status': 'pass', 'dmesg_scope': 'since_baseline',
            'network_counters': {'delta': {'end0': {'rx_dropped': 89, 'rx_errors': 0}}}}, root)
        for direction in ('forward', 'reverse'):
            self.json('iperf-' + direction + '.json', {'start': {'test_start': {'duration': 60}}, 'end': {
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

    def built(self, **options):
        exporter = allure.Export(self.root, **options)
        return exporter, exporter.build()

    def test_native_cases_and_finite_profile_scoped_metrics_preserve_real_values(self):
        self.complete()
        exporter, audit = self.built()
        self.assertEqual(audit['counts']['results'], 78)
        self.assertEqual(audit['counts']['statuses'], {'passed': 78})
        self.assertEqual(audit['counts']['observed_device_cases'], 63)
        self.assertEqual(audit['counts']['observed_selftests'], 4)
        self.assertEqual(len(audit['metrics']), 12)
        values = {m['key'].removeprefix(audit['profile_id'] + '.'): m['value'] for m in audit['metrics']}
        self.assertEqual(values['diagnostics.i2c_recoveries'], 17)
        self.assertEqual(values['diagnostics.battery_errors'], 25)
        self.assertEqual(values['cpu.bogo_ops_per_second'], 990.93)
        self.assertEqual(values['cpu.peak_temperature_c'], 85.922)
        self.assertEqual(values['ufs.write_mib_s'], 20)
        self.assertEqual(values['ufs.read_mib_s'], 30)
        self.assertEqual(values['memory.duration_seconds'], 52.67)
        for metric in audit['metrics']:
            self.assertEqual(set(metric), {'id', 'key', 'value', 'start', 'stop'})
            self.assertTrue(metric['key'].startswith(audit['profile_id'] + '.'))
            self.assertTrue(all(math.isfinite(metric[k]) for k in ('value', 'start', 'stop')))
        verdict = next(r for r in exporter.results if r['fullName'].endswith('qualification.verdict'))
        self.assertIn('battery_errors: 25', verdict['description'])
        self.assertEqual(verdict['status'], 'passed')

    def test_failed_early_run_has_explicit_not_run_and_no_fabricated_metrics(self):
        self.json('summary.json', {'status': 'failed', 'phases': [
            {'name': 'tools-preflight', 'status': 'passed'},
            {'name': 'install-candidate', 'status': 'failed', 'error': 'prepare timeout'}]})
        exporter, audit = self.built()
        self.assertEqual(audit['controller_status'], 'failed')
        self.assertEqual(audit['counts']['statuses'], {'passed': 1, 'failed': 2, 'broken': 11})
        self.assertEqual(audit['counts']['observed_device_cases'], 0)
        self.assertEqual(audit['metrics'], [])
        self.assertEqual(len(audit['incomplete_measurements']), 12)
        missing = [r for r in exporter.results if r['fullName'].startswith('flipperone.phase.') and r['status'] == 'broken']
        self.assertEqual(len(missing), 8)
        self.assertTrue(all('NOT RUN' in r['statusDetails']['message'] for r in missing))

    def test_critical_console_fault_cannot_be_hidden_by_passing_phases(self):
        self.complete()
        self.json('probe-evidence.json', {'faults': [{'event': 'fault', 'text': 'Kernel panic - not syncing'}]})
        exporter, audit = self.built()
        self.assertEqual(audit['controller_status'], 'passed')
        self.assertEqual(audit['evidence_status'], 'failed')
        failed = [r for r in exporter.results if r['status'] == 'failed']
        self.assertEqual(len(failed), 1)
        self.assertIn('Kernel panic', failed[0]['description'])

    def test_missing_measurements_are_omitted_but_observed_zero_is_retained(self):
        self.complete()
        self.json('dut-evidence/results/memory.json', {'status': 'pass'})
        (self.root / 'dut-evidence/results/new-dmesg.log').write_text('')
        self.json('iperf-reverse.json', {'end': {'sum_received': {'bits_per_second': 940000000}}})
        exporter, audit = self.built()
        values = {m['key'].removeprefix(audit['profile_id'] + '.'): m['value'] for m in audit['metrics']}
        self.assertEqual(values['diagnostics.battery_errors'], 0)
        self.assertEqual(values['diagnostics.i2c_recoveries'], 0)
        self.assertNotIn('memory.duration_seconds', values)
        self.assertNotIn('diagnostics.tcp_retransmits_reverse', values)
        self.assertEqual({m['key'] for m in audit['incomplete_measurements']},
                         {'memory.duration_seconds', 'diagnostics.tcp_retransmits_reverse'})
        self.assertIn('INCOMPLETE measurements', exporter.results[-1]['description'])

    def test_history_stable_across_runs_and_builds_but_not_workload_profiles(self):
        self.complete()
        first, a = self.built()
        self.complete(run_id='456')
        self.json('candidate.json', {'linux': {'expect': {'BUILD_ID': '9999', 'kernel': 'new-kernel', 'profile': 'Desktop'}}})
        second, b = self.built()
        self.assertEqual(a['profile_id'], b['profile_id'])
        self.assertEqual([r['historyId'] for r in first.results], [r['historyId'] for r in second.results])
        self.assertNotEqual(first.results[0]['uuid'], second.results[0]['uuid'])
        self.complete(seconds=60)
        short, c = self.built()
        self.assertNotEqual(a['profile_id'], c['profile_id'])
        self.assertTrue(set(m['key'] for m in a['metrics']).isdisjoint(m['key'] for m in c['metrics']))
        self.assertNotEqual(first.results[0]['historyId'], short.results[0]['historyId'])

    def test_explicit_reference_connects_failed_legacy_profile_without_fake_execution(self):
        reference = self.base / 'reference'
        reference.mkdir()
        self.complete(seconds=1200, run_id='long', root=reference)
        self.json('summary.json', {'status': 'failed', 'github_run_id': 'failed', 'phases': []})
        _, audit = self.built(profile_reference=reference)
        original = allure.Export(reference)
        self.assertEqual(audit['profile_id'], original.profile_id)
        self.assertEqual(audit['profile_reference_run_id'], 'long')
        self.assertEqual(audit['metrics'], [])
        self.complete(seconds=120)
        with self.assertRaises(report.ReportError):
            self.built(profile_reference=reference)

    def test_junit_fail_error_skip_and_checkpoint_identity_are_preserved(self):
        self.complete()
        (self.root / 'before-devices.xml').write_text('<testsuite>'
            '<testcase name="device-fail"><failure message="mismatch"/></testcase>'
            '<testcase name="device-error"><error message="unavailable"/></testcase>'
            '<testcase name="device-skip"><skipped message="unsupported"/></testcase></testsuite>')
        exporter, _ = self.built()
        cases = {r['fullName']: r for r in exporter.results}
        for suffix, expected in (('fail', 'failed'), ('error', 'broken'), ('skip', 'skipped')):
            self.assertEqual(cases['flipperone.devices.before.device-' + suffix]['status'], expected)
        self.assertNotEqual(cases['flipperone.devices.after-stress.test_device_0']['historyId'],
                            cases['flipperone.devices.after-reboot.test_device_0']['historyId'])
        self.assertEqual(cases['flipperone.devices.before.coverage']['status'], 'broken')

    def test_only_sanitized_allowlisted_attachments_and_safe_svg_are_exported(self):
        self.complete()
        self.json('provenance.json', {'secret': 'private-literal', 'api_token': 'private-token',
            'url': 'https://example.test/?X-Amz-Credential=hidden'})
        self.json('initial.json', {'password': 'UNREAD-INITIAL-SECRET'})
        dut = self.root / 'dut-evidence/results'
        (dut / 'cpu.log').write_text('known private-literal\nAuthorization: Bearer private-bearer\n'
            'Default credentials: admin / private-default\n')
        (dut / 'cpu-console.rx.bin').write_text('UNREAD-RAW-UART')
        (dut / 'telemetry.csv').write_text('timestamp_utc,stage,kind,sensor,value,unit\n'
            '2026-10-15T14:00:00Z,cpu,temperature,<script>evil</script>,85000,mC\n')
        exporter, _ = self.built()
        blob = b'\n'.join(exporter.files.values()).decode()
        for secret in ('private-literal', 'private-token', 'private-bearer', 'private-default',
                       'UNREAD-INITIAL-SECRET', 'UNREAD-RAW-UART', 'X-Amz-Credential'):
            self.assertNotIn(secret, blob)
        svg = next(v for k, v in exporter.files.items() if k.endswith('.svg'))
        parsed = ET.fromstring(svg)
        self.assertEqual(parsed.tag, '{http://www.w3.org/2000/svg}svg')
        self.assertNotIn(b'<script>', svg)

    def test_unsafe_archive_or_output_does_not_leave_partial_results(self):
        with tarfile.open(self.root / 'dut-evidence.tar.gz', 'w:gz') as target:
            member = tarfile.TarInfo('../escape')
            member.size = 4
            target.addfile(member, io.BytesIO(b'evil'))
        output = self.base / 'output'
        with self.assertRaises(report.ReportError):
            allure.export(self.root, output)
        self.assertFalse(output.exists())
        self.assertFalse((self.base / 'escape').exists())
        (self.root / 'dut-evidence.tar.gz').unlink()
        output.mkdir()
        (output / 'keep.txt').write_text('retain')
        with self.assertRaises(report.ReportError):
            allure.export(self.root, output)
        self.assertEqual((output / 'keep.txt').read_text(), 'retain')
        link = self.base / 'link'
        link.symlink_to(output, target_is_directory=True)
        with self.assertRaises(report.ReportError):
            allure.export(self.root, link)

    def test_missing_native_timestamps_omit_metrics_and_explain_in_visible_result(self):
        self.complete()
        path = self.root / 'summary.json'
        summary = json.loads(path.read_text())
        del summary['started_at'], summary['finished_at']
        path.write_text(json.dumps(summary))
        exporter, audit = self.built()
        self.assertEqual(audit['metrics'], [])
        self.assertEqual(len(audit['incomplete_measurements']), 12)
        self.assertIn('INCOMPLETE measurements', exporter.results[-1]['description'])
        self.assertNotIn('start', exporter.results[-1])

    def test_cli_output_manifest_attachments_and_overrides_are_consistent(self):
        self.complete()
        output = self.base / 'output'
        self.assertEqual(allure.main(['--results', str(self.root), '--output', str(output),
            '--run-id', 'override', '--run-url', 'https://example.test/run']), 0)
        audit = json.loads((output / 'export-audit.json').read_text())
        self.assertEqual(audit['run']['id'], 'override')
        results = [json.loads(p.read_text()) for p in output.glob('*-result.json')]
        self.assertEqual(len(results), audit['counts']['results'])
        self.assertEqual(json.loads((output / 'run-metrics-perf.json').read_text()), audit['metrics'])
        for result in results:
            for attachment in result['attachments']:
                self.assertTrue((output / attachment['source']).is_file())


if __name__ == '__main__':
    unittest.main()
