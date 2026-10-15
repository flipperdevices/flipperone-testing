import contextlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from nightly import report


class NightlyReport(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def write_json(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def archive(self, files=(), special=()):
        with tarfile.open(self.root / 'dut-evidence.tar.gz', 'w:gz') as target:
            for name, value in files:
                data = value if isinstance(value, bytes) else value.encode()
                member = tarfile.TarInfo(name)
                member.size = len(data)
                target.addfile(member, io.BytesIO(data))
            for member in special:
                target.addfile(member)

    def complete(self):
        self.write_json('summary.json', {'status': 'passed', 'started_at': 0, 'finished_at': 93,
            'workload_profile': 'peak-smoke', 'budgets': {'controller_seconds': 2700},
            'phases': [{'name': name, 'status': 'passed', 'seconds': 60 if name == 'cpu-stress' else 1}
                       for name, *_ in report.PHASES]})
        self.write_json('workflow-status.json', {'status': 'success', 'run_id': '123',
            'url': 'https://github.com/example/repo/actions/runs/123'})
        for name in ('baseline', 'cpu', 'memory', 'storage', 'selftests', 'final-check'):
            self.write_json('dut-evidence/results/' + name + '.json', {'status': 'pass'})
        self.write_json('dut-evidence/results/cpu.json', {'status': 'pass', 'duration_seconds': 60.2,
            'argv': ['stress-ng', '--cpu', '0', '--timeout', '60s', '--verify']})
        self.write_json('dut-evidence/results/selftests.json', {'status': 'pass', 'tests': [
            {'test': name, 'returncode': 0, 'tap': {'cases': 0 if name.startswith('rseq') else 4,
             'failed': 0, 'skipped': 0}} for name in report.SELFTESTS]})
        self.write_json('dut-evidence/results/storage.json', {'status': 'pass',
            'verification': {'written_bytes': 1048576, 'verified_bytes': 1048576,
             'job': {'write': {'bw_bytes': 22020096}, 'read': {'bw_bytes': 32505856}}}})
        for direction in ('forward', 'reverse'):
            self.write_json('iperf-' + direction + '.json', {'end': {
                'sum_received': {'bits_per_second': 940000000, 'seconds': 60},
                'sum_sent': {'retransmits': 2}}})
        for name in ('before', 'after-stress', 'after-reboot'):
            (self.root / (name + '-devices.xml')).write_text('<testsuites><testsuite>' +
                '<testcase name="device"/>' * 21 + '</testsuite></testsuites>')
        (self.root / 'dut-evidence/results/telemetry.csv').write_text(
            'timestamp_utc,stage,kind,sensor,value,unit\n'
            '2026-10-15T11:00:00Z,cpu,temperature,bigcore,50000,mC\n'
            '2026-10-15T11:00:05Z,cpu,temperature,bigcore,84000,mC\n'
            '2026-10-15T11:00:05Z,cpu,cpu_frequency,policy0,1800000,kHz\n')

    def test_complete_evidence_uses_actual_durations_and_metrics(self):
        self.complete()
        document = report.render(self.root)
        self.assertIn('Passed the selected criteria', document)
        self.assertIn('63/63', document)
        self.assertIn('peak-smoke', document)
        self.assertIn('1:00.2', document)
        self.assertIn('--timeout 60s', document)
        self.assertNotIn('1200s', document)
        self.assertIn('21.00 MiB/s', document)
        self.assertIn('31.00 MiB/s', document)
        self.assertIn('1 048 576 B', document)
        self.assertIn('940.00 Mbit/s', document)
        self.assertIn('84.0 °C', document)
        self.assertIn('<svg', document)
        self.assertIn('1.800 / 1.800 / 1.800 GHz', document)
        self.assertIn('awaiting external confirmation', document)
        self.assertNotIn('<script', document)
        self.assertNotIn('src=', document)

    def test_missing_summary_and_workflow_failure_are_distinct(self):
        empty = report.render(self.root)
        self.assertIn('Evidence is incomplete', empty)
        self.assertEqual(empty.count('>NOT RUN</span>'), 17)
        self.assertNotIn('Passed the selected criteria', empty)
        self.write_json('workflow-status.json', {'status': 'failure', 'run_id': '123',
            'steps': {'origin': 'success', 'resolve': 'failure', 'qualify': 'skipped'}})
        failed = report.render(self.root)
        self.assertIn('The run failed', failed)
        self.assertIn('Run 123', failed)
        self.assertIn('Failed steps: resolve', failed)
        self.assertIn('Missing summary', failed)

    def test_failed_skipped_and_not_run_phases_are_not_conflated(self):
        self.write_json('summary.json', {'status': 'failed', 'phases': [
            {'name': 'tools-preflight', 'status': 'passed'},
            {'name': 'install-candidate', 'status': 'failed', 'error': 'prepare timeout'},
            {'name': 'cpu-stress', 'status': 'skipped'}]})
        document = report.render(self.root)
        self.assertIn('prepare timeout', document)
        self.assertIn('>FAIL</span>', document)
        self.assertIn('>SKIPPED</span>', document)
        self.assertIn('>NOT RUN</span>', document)

    def test_workflow_failure_cannot_be_hidden_by_passing_summary(self):
        self.complete()
        self.write_json('workflow-status.json', {'status': 'cancelled'})
        self.assertEqual(report.load_model(report.Evidence(self.root))['status'], 'failed')

    def test_incomplete_or_failed_selftests_and_junit_cannot_pass(self):
        self.complete()
        for result, expected in (({}, 'incomplete'),
                                 ({'test': report.SELFTESTS[0], 'returncode': 0,
                                   'tap': {'cases': 1, 'skipped': 1}}, 'incomplete'),
                                 ({'test': report.SELFTESTS[0], 'returncode': 0,
                                   'tap': {'cases': 1, 'failed': 1}}, 'failed')):
            with self.subTest(result=result):
                self.write_json('dut-evidence/results/selftests.json', {'status': 'pass', 'tests': [result]})
                self.assertEqual(report.load_model(report.Evidence(self.root))['status'], expected)
        self.complete()
        (self.root / 'before-devices.xml').write_text('<testsuite><testcase><skipped/></testcase></testsuite>')
        model = report.load_model(report.Evidence(self.root))
        self.assertEqual(model['status'], 'incomplete')
        self.assertEqual(model['devices']['before']['skipped'], 1)

    def test_untrusted_html_secrets_and_raw_inputs_are_not_published(self):
        self.write_json('summary.json', {'status': 'failed', 'password': 'known-value', 'phases': [
            {'name': 'install-candidate', 'status': 'failed', 'error':
             '<script>alert("x")</script> known-value\nDefault credentials: user / hidden-banner\n'
             'Authorization: Bearer hidden-bearer\nsshpass -p hidden-cli ssh example\n'
             '"ssh_password": "hidden-json"\napi_token=hidden-prefixed\n'
             'token=hidden-token https://user:hidden-url@example.org\n(last: RAW-UART-TAIL)'}]})
        self.write_json('run-origin.json', {'run_id': '<img src=x onerror=alert(1)>', 'url': 'javascript:alert(1)'})
        (self.root / 'initial.json').write_text('PRIVATE-INITIAL-JSON')
        (self.root / 'cpu-console.rx.bin').write_text('RAW-ROOT-UART')
        self.archive([('results/cpu-console.rx.bin', 'RAW-ARCHIVE-UART'),
                      ('results/arbitrary.log', 'PRIVATE-UNKNOWN-LOG')])
        document = report.render(self.root)
        self.assertIn('&lt;script&gt;', document)
        self.assertIn('&lt;img', document)
        for forbidden in ('<script>', '<img', 'javascript:', 'known-value', 'hidden-banner',
                          'hidden-bearer', 'hidden-cli', 'hidden-token', 'hidden-url',
                          'hidden-json', 'hidden-prefixed',
                          'RAW-UART-TAIL', 'PRIVATE-INITIAL-JSON', 'RAW-ROOT-UART',
                          'RAW-ARCHIVE-UART', 'PRIVATE-UNKNOWN-LOG'):
            self.assertNotIn(forbidden, document)

    def test_unsafe_archive_members_are_rejected_without_extraction(self):
        for name in ('../escape', '/absolute', 'results/../../escape', 'results\\escape'):
            with self.subTest(name=name):
                self.archive([(name, 'private')])
                with self.assertRaises(report.ReportError):
                    report.render(self.root)
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                member = tarfile.TarInfo('results/link')
                member.type, member.linkname = kind, '../../outside'
                self.archive(special=[member])
                with self.assertRaises(report.ReportError):
                    report.render(self.root)
        self.assertFalse((self.root / 'results').exists())
        self.assertFalse((self.root / 'escape').exists())

    def test_archives_have_size_count_and_duplicate_limits(self):
        self.archive([('results/cpu.log', 'X' * 100)])
        with patch.object(report, 'MAX_FILE', 50), self.assertRaises(report.ReportError):
            report.render(self.root)
        self.archive([('results/cpu.log', 'one'), ('./results/cpu.log', 'two')])
        with self.assertRaises(report.ReportError):
            report.render(self.root)
        self.archive([('a', '1'), ('b', '2')])
        with patch.object(report, 'MAX_MEMBERS', 1), self.assertRaises(report.ReportError):
            report.render(self.root)
        self.archive([('ignored', b'\0' * 6000)])
        with patch.object(report, 'MAX_ARCHIVE', 2000), self.assertRaises(report.ReportError):
            report.render(self.root)

    def test_symlink_inputs_and_invalid_documents_fail_closed(self):
        outside = self.root / 'outside.json'
        outside.write_text('{}')
        (self.root / 'summary.json').symlink_to(outside)
        with self.assertRaises(report.ReportError):
            report.render(self.root)
        (self.root / 'summary.json').unlink()
        for invalid in ('{"status":"passed","status":"failed"}', '{"x": NaN}', '{"x": 1e999}', '{'):
            with self.subTest(invalid=invalid):
                (self.root / 'summary.json').write_text(invalid)
                with self.assertRaises(report.ReportError):
                    report.render(self.root)
        with self.assertRaises(report.ReportError):
            report.junit(b'<!DOCTYPE x [<!ENTITY e "secret">]><testsuite/>')

    def test_legacy_fault_events_are_detected_without_raw_captures(self):
        self.write_json('probe-evidence.json', {'files': ['fone01/events.jsonl']})
        path = self.root / 'debug-probe-events/fone01'
        path.mkdir(parents=True)
        (path / 'events.jsonl').write_text(json.dumps({'event': 'fault', 'at': 'now',
            'text': 'Kernel panic - not syncing'}) + '\n')
        (path / 'cpu-console.rx.bin').write_text('RAW-SECRET')
        document = report.render(self.root)
        self.assertIn('Kernel panic - not syncing', document)
        self.assertIn('The run failed', document)
        self.assertNotIn('RAW-SECRET', document)

    def test_diagnostics_use_pre_reboot_delta_without_changing_pass(self):
        self.complete()
        base = self.root / 'dut-evidence/results'
        (base / 'baseline-dmesg.log').write_text('WARNING: driver\nASoC error\n')
        (base / 'final-dmesg.log').write_text('WARNING: driver\n')
        # The last check is a new boot; its log must not replace stress history.
        (base / 'new-dmesg.log').write_text('SDA held low\n' * 5)
        history = 'dut-evidence/results/history/final-check-123'
        self.write_json(history + '/final-check.json', {'status': 'pass', 'boot_id': 'before',
            'network_counters': {'delta': {'end0': {'rx_dropped': 8, 'rx_errors': 0}}}})
        (self.root / history / 'new-dmesg.log').write_text('SDA held low\n' * 2)
        document = report.render(self.root)
        self.assertIn('Passed the selected criteria', document)
        self.assertIn('baseline 0, post-stress delta 2', document)
        self.assertIn('Dropped counter delta across interfaces: 8', document)
        self.assertIn('Kernel WARN', document)
        self.assertIn('HDMI / ASoC', document)

    def test_memory_progress_and_new_vm_stage_are_reported(self):
        self.complete()
        self.write_json('dut-evidence/results/memory.json', {'status': 'pass',
            'argv': ['memtester', '16M', '1'], 'duration_seconds': 5,
            'vm_stress': {'returncode': 0, 'duration_seconds': 45,
                          'argv': ['stress-ng', '--vm', '2', '--vm-bytes', '512M']}})
        (self.root / 'dut-evidence/results/memory.log').write_text(
            'got 16MB (16777216 bytes), trying mlock ...locked.\n'
            '  Random Value: 0\b1\bok\n  Compare XOR: ok\n')
        document = report.render(self.root)
        self.assertIn('2 checks ok', document)
        self.assertIn('mlock: locked', document)
        self.assertIn('RAM / VM stress', document)
        self.assertIn('--vm-bytes 512M', document)
        self.assertIn('45.00 s', document)

    def test_render_failure_returns_nonzero_and_preserves_previous_output(self):
        output = self.root / 'report.html'
        output.write_text('previous valid report')
        (self.root / 'summary.json').write_text('MALFORMED-SECRET')
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(report.main(['--results', str(self.root), '--output', str(output)]), 1)
        self.assertEqual(output.read_text(), 'previous valid report')
        self.assertNotIn('MALFORMED-SECRET', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
