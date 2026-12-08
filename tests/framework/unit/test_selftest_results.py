import contextlib
import io
from pathlib import Path
import tempfile
import unittest
import json
from tests.product.compute.selftests import SELFTESTS
from unittest import mock
from tests.product import workload_agent as dut_runner
import fone_testing.execution.qualification as run
ROOT = Path(__file__).resolve().parents[3]


class NativeNightly(unittest.TestCase):
    def test_each_selftest_accumulates_without_early_or_recovered_success(self):
        previous = {}
        for index, name in enumerate(SELFTESTS):
            result = {'status': 'pass', 'started_at': '2026-10-15T01:00:00Z',
                      'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1,
                      'required_tests': list(SELFTESTS), 'tests': [{'test': name, 'returncode': 0, 'tap': {'cases': 1, 'failed': 0, 'skipped': 0}}]}
            previous = dut_runner.merge_selftest_result(previous, result, name)
            self.assertEqual(len(previous['tests']), index + 1)
            self.assertEqual(previous['status'], 'pass' if index == len(SELFTESTS) - 1 else 'incomplete')
        duplicate = dut_runner.merge_selftest_result(previous, result, name)
        self.assertEqual(duplicate['status'], 'fail')
        result = {'status': 'fail', 'required_tests': list(SELFTESTS), 'error': 'Failed TAP', 'started_at': '2026-10-15T01:00:00Z',
                  'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1}
        failed = dut_runner.merge_selftest_result({}, result, SELFTESTS[0])
        self.assertEqual(failed['status'], 'fail')
        self.assertEqual(failed['tests'][0]['status'], 'fail')
        for name in SELFTESTS[1:]:
            passing = {**result, 'status': 'pass', 'tests': [{'test': name, 'returncode': 0}]}
            failed = dut_runner.merge_selftest_result(failed, passing, name)
        self.assertEqual(failed['status'], 'fail')
        self.assertEqual(failed['error'], 'Failed TAP')

    def test_individual_selftest_cli_preserves_all_results_and_rejects_duplicates(self):
        class Monitor:
            samples, maximum_mc, error = 1, 50000, None
            def __init__(self, *args): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binaries, output = root / 'binaries', root / 'results'
            (root / 'manifest.json').write_text(json.dumps({'selftests': [{'path': 'selftests/' + name} for name in SELFTESTS]}))
            for name in SELFTESTS:
                binary = binaries / name
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_text('fake executable')
                binary.chmod(0o700)
            def command(argv, timeout, log, *args, **kwargs):
                Path(log).write_text('TAP version 13\n1..1\nok 1 assertion\n')
                return {'argv': argv, 'returncode': 0, 'duration_seconds': 0.01,
                        'started_at': '2026-10-15T00:00:00Z', 'timeout_seconds': timeout}
            with mock.patch.object(dut_runner, 'Monitor', Monitor), \
                    mock.patch.object(dut_runner, 'load_baseline', return_value={'boot_id': 'fake'}), \
                    mock.patch.object(dut_runner, 'run_command', side_effect=command) as invoked, \
                    contextlib.redirect_stdout(io.StringIO()):
                for index, name in enumerate(SELFTESTS):
                    args = ['--output', str(output), 'selftests', '--selftest-dir', str(binaries), '--test', name]
                    self.assertEqual(dut_runner.main(args), 0)
                    aggregate = run.read_json(output / 'selftests.json')
                    self.assertEqual(len(aggregate['tests']), index + 1)
                    self.assertEqual(aggregate['status'], 'pass' if index == len(SELFTESTS) - 1 else 'incomplete')
                self.assertEqual(invoked.call_count, len(SELFTESTS))
                self.assertEqual(dut_runner.main(args), 1)
                self.assertEqual(invoked.call_count, len(SELFTESTS))
                self.assertEqual(run.read_json(output / 'selftests.json')['status'], 'fail')
                self.assertEqual(len(list((output / 'selftest-attempts').glob('*.json'))), len(SELFTESTS) + 1)
