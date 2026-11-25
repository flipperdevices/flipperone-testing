import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import pytest

import fone_testing.execution.qualification as run
from fone_testing.platforms.linux.scenarios import scenario_reply
from tests.framework.fakes import scenario_loader

# The kselftest stage and the stage services it shares, loaded the DUT way.
kselftest = scenario_loader.load('kselftest')
watchdog = scenario_loader.load('_watchdog')
ROOT = Path(__file__).resolve().parents[3]


def _start(request):
    """``kselftest.py run`` with ``request`` on stdin; (exit code, reply)."""
    stdout = io.StringIO()
    with mock.patch('sys.stdin', io.StringIO(json.dumps(request))), contextlib.redirect_stdout(stdout):
        code = kselftest.main(['run'])
    return code, scenario_reply(stdout.getvalue().encode(), code, 'dut-stage')


class NativeNightly(unittest.TestCase):
    def test_each_selftest_accumulates_without_early_or_recovered_success(self):
        previous = {}
        for index, name in enumerate(kselftest.SELFTESTS):
            result = {'status': 'pass', 'started_at': '2026-10-15T01:00:00Z',
                      'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1,
                      'tests': [{'test': name, 'returncode': 0, 'tap': {'cases': 1, 'failed': 0, 'skipped': 0}}]}
            previous = kselftest.merge_selftest_result(previous, result, name)
            self.assertEqual(len(previous['tests']), index + 1)
            self.assertEqual(previous['status'], 'pass' if index == 3 else 'incomplete')
        duplicate = kselftest.merge_selftest_result(previous, result, name)
        self.assertEqual(duplicate['status'], 'fail')
        result = {'status': 'fail', 'error': 'Failed TAP', 'started_at': '2026-10-15T01:00:00Z',
                  'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1}
        failed = kselftest.merge_selftest_result({}, result, kselftest.SELFTESTS[0])
        self.assertEqual(failed['status'], 'fail')
        self.assertEqual(failed['tests'][0]['status'], 'fail')
        for name in kselftest.SELFTESTS[1:]:
            passing = {**result, 'status': 'pass', 'tests': [{'test': name, 'returncode': 0}]}
            failed = kselftest.merge_selftest_result(failed, passing, name)
        self.assertEqual(failed['status'], 'fail')
        self.assertEqual(failed['error'], 'Failed TAP')

    def test_individual_selftest_cli_preserves_all_results_and_rejects_duplicates(self):
        class Monitor:
            samples, maximum_mc, error = 1, 50000, None
            def __init__(self, *args): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            binaries, output = root / 'binaries', root / 'results'
            for name in kselftest.SELFTESTS:
                binary = binaries / name
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_text('fake executable')
                binary.chmod(0o700)
            def command(argv, timeout, log, *args, **kwargs):
                Path(log).write_text('TAP version 13\n1..1\nok 1 assertion\n')
                return {'argv': argv, 'returncode': 0, 'duration_seconds': 0.01,
                        'started_at': '2026-10-15T00:00:00Z', 'timeout_seconds': timeout}
            with mock.patch.object(watchdog, 'Monitor', Monitor), \
                    mock.patch.object(watchdog, 'load_baseline', return_value={'boot_id': 'fake'}), \
                    mock.patch.object(watchdog, 'run_command', side_effect=command) as invoked:
                for index, name in enumerate(kselftest.SELFTESTS):
                    request = {'output': str(output), 'selftest_dir': str(binaries), 'test': name}
                    self.assertEqual(_start(request)[0], 0)
                    aggregate = run.read_json(output / 'selftests.json')
                    self.assertEqual(len(aggregate['tests']), index + 1)
                    self.assertEqual(aggregate['status'], 'pass' if index == 3 else 'incomplete')
                self.assertEqual(invoked.call_count, 4)
                self.assertEqual(_start(request)[0], 1)
                self.assertEqual(invoked.call_count, 4)
                self.assertEqual(run.read_json(output / 'selftests.json')['status'], 'fail')
                self.assertEqual(len(list((output / 'selftest-attempts').glob('*.json'))), 5)


def test_aggregate_completes_across_four_attempts_with_moved_history(tmp_path):
    # Each attempt reads the aggregate before its rotation moves it into history/selftests-<n>/.
    binaries, output = tmp_path / 'binaries', tmp_path / 'results'
    for name in kselftest.SELFTESTS:
        binary = binaries / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text('fake executable')
        binary.chmod(0o700)

    def command(argv, timeout, log, *args, **kwargs):
        Path(log).write_text('TAP version 13\n1..1\nok 1 assertion\n')
        return {'argv': argv, 'returncode': 0, 'duration_seconds': 0.01,
                'started_at': '2026-10-15T00:00:00Z', 'timeout_seconds': timeout}

    class Monitor:
        samples, maximum_mc, error = 1, 50000, None

        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    with mock.patch.object(watchdog, 'Monitor', Monitor), \
            mock.patch.object(watchdog, 'load_baseline', return_value={'boot_id': 'fake'}), \
            mock.patch.object(watchdog, 'run_command', side_effect=command) as invoked:
        for name in kselftest.SELFTESTS:
            request = {'output': str(output), 'selftest_dir': str(binaries), 'test': name}
            assert _start(request)[0] == 0
        aggregate = json.loads((output / 'selftests.json').read_text())
        assert aggregate['status'] == 'pass'
        assert [value['test'] for value in aggregate['tests']] == list(kselftest.SELFTESTS)
        history = sorted((output / 'history').iterdir())
        assert [path.name.rpartition('-')[0] for path in history] == ['selftests'] * 3
        assert [sorted(child.name for child in path.iterdir()) for path in history] == [['selftests.json']] * 3
        assert [len(json.loads((path / 'selftests.json').read_text())['tests']) for path in history] == [1, 2, 3]
        # Logs and attempt files stay at the top, one per binary.
        assert len(list(output.glob('selftest-*.log'))) == 4
        assert len(list((output / 'selftest-attempts').glob('*.json'))) == 4
        # A repeated attempt is refused before its binary runs.
        code, reply = _start(request)
        assert (code, reply['value']['status']) == (1, 'error'), reply
        assert 'already attempted' in reply['error']
        assert invoked.call_count == 4
        assert json.loads((output / 'selftests.json').read_text())['status'] == 'fail'


@pytest.mark.parametrize('aggregate', [b'{"stage": "selftests", "tests": [', b'[]', b'\xff'],
                         ids=['not-json', 'not-an-object', 'not-utf8'])
def test_an_unreadable_aggregate_is_kept_and_the_attempt_fails(tmp_path, aggregate):
    # The earlier attempts' record is never overwritten by a merge that could not read it:
    # the attempt fails before its binary, writes only its attempt file, and replies.
    binaries, output = tmp_path / 'binaries', tmp_path / 'results'
    output.mkdir()
    (output / 'selftests.json').write_bytes(aggregate)
    name = kselftest.SELFTESTS[0]
    with mock.patch.object(watchdog, 'load_baseline', return_value={'boot_id': 'fake'}), \
            mock.patch.object(watchdog, 'run_command') as invoked:
        code, reply = _start({'output': str(output), 'selftest_dir': str(binaries), 'test': name})
    assert (output / 'selftests.json').read_bytes() == aggregate
    assert (code, reply['value']['stage'], reply['value']['status']) == (1, 'selftests', 'error'), reply
    assert 'selftests.json' in reply['error'] and 'kept' in reply['error']
    assert not (output / 'history').exists() and not invoked.called
    attempt, = (output / 'selftest-attempts').iterdir()
    assert json.loads(attempt.read_text())['status'] == 'error'


VALID = {'selftest_dir': '/var/tmp/fone-nightly/tools/selftests', 'test': 'pidfd/pidfd_open_test'}
# Each case is a valid request that breaks one rule of the runner's selftests command line.
REFUSED = {
    'test-outside-selftests': {**VALID, 'test': 'pidfd/other'},
    'test-null': {**VALID, 'test': None},
    'timeout-301': {**VALID, 'timeout': 301},
    'timeout-zero': {**VALID, 'timeout': 0},
    'timeout-true': {**VALID, 'timeout': True},
    'timeout-text': {**VALID, 'timeout': '120'},
    'relative-selftest-dir': {**VALID, 'selftest_dir': 'tools/selftests'},
    'unnormalised-selftest-dir': {**VALID, 'selftest_dir': '/var/tmp/../tmp/tools/selftests'},
    'nul-selftest-dir': {**VALID, 'selftest_dir': '/var/tmp/\x00/selftests'},
    'missing-selftest-dir': {'test': 'pidfd/pidfd_open_test'},
    'unknown-key': {**VALID, 'seconds': 5},
    'max-temp-zero': {**VALID, 'max_temp_mc': 0},
    'max-temp-true': {**VALID, 'max_temp_mc': True},
}


@pytest.mark.parametrize('case', sorted(REFUSED))
def test_kselftest_requests_are_refused_without_writing(tmp_path, case):
    output = tmp_path / 'results'
    with mock.patch.object(watchdog, 'run_command') as invoked:
        code, reply = _start({**REFUSED[case], 'output': str(output)})
    assert (code, reply['value']['stage'], reply['value']['status']) == (2, 'selftests', 'refused')
    assert not output.exists() and not invoked.called


@pytest.mark.parametrize('argv', [[], ['run', 'extra'], ['selftests'], ['run', '--test']])
def test_kselftest_takes_exactly_the_run_action(tmp_path, argv):
    output = tmp_path / 'results'
    stdout = io.StringIO()
    with mock.patch('sys.stdin', io.StringIO(json.dumps({**VALID, 'output': str(output)}))), \
            contextlib.redirect_stdout(stdout):
        code = kselftest.main(argv)
    reply = scenario_reply(stdout.getvalue().encode(), code, 'dut-selftests')
    assert (code, reply['value']['status'], reply['error_code']) == (2, 'refused', 'refused')
    assert not output.exists()


@pytest.mark.parametrize('request_', [{**VALID}, {**VALID, 'timeout': 300, 'max_temp_mc': 95000},
                                      {'selftest_dir': VALID['selftest_dir']}], ids=['one', 'bounds', 'all-four'])
def test_the_valid_requests_of_the_refused_cases_are_accepted(tmp_path, request_):
    args = kselftest.parse_request({**request_, 'output': str(tmp_path / 'results')})
    assert args.selftest_dir == Path(VALID['selftest_dir'])
    assert args.test == request_.get('test')
    assert args.timeout == request_.get('timeout', 120)
