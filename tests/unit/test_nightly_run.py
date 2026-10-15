import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nightly import run


class RunContracts(unittest.TestCase):
    def collector(self, directory):
        root = Path(directory)
        suite = run.Suite(SimpleNamespace(output=root / 'results', started_at=None, timeout_seconds=60))
        suite.results = [{'name': name, 'status': 'passed', 'seconds': 0} for name in run.REQUIRED_PHASES]
        lease = {'lease': 'lease-123', 'duts': [{'name': 'dut0', 'place': 'fone01', 'kind': 'probe',
                 'network': {'password': 'known-password'}}]}
        run.write_json(root / 'lease.json', lease)
        session = {'id': 'session-123', 'place': 'fone01', 'phase': 'job', 'lease': 'lease-123',
                   'started': '2026-10-15T11:07:46.946+00:00', 'ended': None}
        run.write_json(root / 'logs/fone01/session.json', session)
        (root / 'logs/fone01/events.jsonl').write_text(json.dumps({
            'event': 'session-start', 'phase': 'job', 'at': session['started']}) + '\n')
        environment = {'FO_LEASE': str(root / 'lease.json'), 'FO_LOG_DIR': str(root / 'logs')}
        return suite, root, environment

    def test_collector_cannot_pass_without_console_evidence(self):
        for missing in ('environment', 'directory', 'events', 'session', 'foreign-session'):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as directory:
                suite, root, environment = self.collector(directory)
                if missing == 'environment':
                    del environment['FO_LOG_DIR']
                elif missing == 'directory':
                    environment['FO_LOG_DIR'] = str(root / 'absent')
                elif missing == 'events':
                    (root / 'logs/fone01/events.jsonl').unlink()
                elif missing == 'session':
                    (root / 'logs/fone01/session.json').unlink()
                else:
                    path = root / 'logs/fone01/session.json'
                    value = run.read_json(path)
                    value['lease'] = 'another-lease'
                    run.write_json(path, value)
                with patch.dict(run.os.environ, environment, clear=True):
                    suite.collect()
                self.assertFalse(run.complete(suite.results))
                self.assertEqual(suite.results[-1]['name'], 'probe-evidence')
                self.assertEqual(suite.results[-1]['status'], 'failed')
                self.assertEqual(run.read_json(root / 'results/summary.json')['status'], 'failed')

    def test_collector_checks_lease_faults_even_when_all_workloads_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            with (root / 'logs/fone01/events.jsonl').open('a') as stream:
                stream.write(json.dumps({'event': 'fault', 'at': '2026-10-15T11:07:50Z',
                    'lease': 'lease-123', 'session': 'session-123',
                    'text': 'Kernel panic: known-password'}) + '\n')
            with patch.dict(run.os.environ, environment, clear=True):
                suite.collect()
            self.assertFalse(run.complete(suite.results))
            self.assertEqual(suite.results[-1]['name'], 'console-faults')
            manifest = run.read_json(root / 'results/probe-evidence.json')
            self.assertEqual(manifest['lease'], 'lease-123')
            self.assertEqual(len(manifest['faults']), 1)
            self.assertNotIn('known-password', json.dumps(manifest))

    def test_collector_passes_with_matching_complete_fault_free_events(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            with patch.dict(run.os.environ, environment, clear=True):
                suite.collect()
            self.assertTrue(run.complete(suite.results))
            self.assertEqual(run.read_json(root / 'results/summary.json')['status'], 'passed')
            self.assertEqual(run.read_json(root / 'results/probe-evidence.json')['sessions'],
                             {'fone01': 'session-123'})

    def test_incomplete_run_is_never_success(self):
        results = [{'name': name, 'status': 'passed'} for name in run.REQUIRED_PHASES]
        self.assertTrue(run.complete(results))
        self.assertFalse(run.complete([]))
        self.assertFalse(run.complete(results[:-1]))
        results[2]['status'] = 'failed'
        self.assertFalse(run.complete(results))

    def test_interrupt_marks_active_phase_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            suite = run.Suite(SimpleNamespace(output=directory, started_at=None, timeout_seconds=60))
            with self.assertRaises(KeyboardInterrupt):
                with suite.phase('cpu-stress'):
                    raise KeyboardInterrupt()
            summary = run.read_json(Path(directory) / 'summary.json')
            self.assertEqual(summary['status'], 'failed')
            self.assertEqual(summary['phases'][0]['status'], 'failed')

    def setUp(self):
        self.expected = {'BUILD_ID': '1228', 'kernel': '7.3.0-rc7-test', 'profile': 'Desktop'}
        self.candidate = {'schema': 1, 'hardware': 'flipper-one', 'linux': {
            'format': 'bundle-tar-zst', 'data_policy': 'reset', 'sha256': 'a' * 64,
            'expect': self.expected}}
        self.response = {'ok': True, 'report': {'ok': True, 'state': 'linux',
            'manifest': self.candidate, 'versions': {'linux': self.expected},
            'steps': [{'name': 'flash-linux', 'result': {'verified': True, 'sha256': 'a' * 64}}]}}

    def test_prepare_requires_write_verification_and_exact_identity(self):
        run.check_prepare(self.candidate, self.response)
        for path, value in [(['ok'], False), (['report', 'ok'], False),
                            (['report', 'versions', 'linux', 'kernel'], 'old'),
                            (['report', 'steps', 0, 'result', 'verified'], False),
                            (['report', 'steps', 0, 'result', 'sha256'], 'b' * 64)]:
            response = copy.deepcopy(self.response)
            obj = response
            for key in path[:-1]:
                obj = obj[key]
            obj[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(run.Failure):
                run.check_prepare(self.candidate, response)

    def test_missing_or_duplicate_write_is_not_success(self):
        for writes in [[], self.response['report']['steps'] * 2]:
            response = copy.deepcopy(self.response)
            response['report']['steps'] = writes
            with self.assertRaises(run.Failure):
                run.check_prepare(self.candidate, response)

    def test_device_smoke_rejects_skips_and_partial_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'junit.xml'
            path.write_text('<testsuites><testsuite><testcase/><testcase/></testsuite></testsuites>')
            run.check_junit(path, 2)
            with self.assertRaises(run.Failure):
                run.check_junit(path, 3)
            path.write_text('<testsuite><testcase><skipped/></testcase></testsuite>')
            with self.assertRaises(run.Failure):
                run.check_junit(path, 1)

    def test_iperf_requires_real_traffic_in_both_summaries(self):
        complete = {'end': {side: {'bytes': 100, 'bits_per_second': 1000}
                            for side in ('sum_sent', 'sum_received')}}
        run.check_iperf(complete)
        for bad in [{}, {'error': 'connection refused'}, {'end': {'sum_sent': complete['end']['sum_sent']}}]:
            with self.assertRaises(run.Failure):
                run.check_iperf(bad)

    def test_diagnostics_redact_nested_credentials_without_mutating_runtime(self):
        response = {'lease': {'duts': [{'network': {'password': 'sensitive', 'address': '10.1.1.1'}}]},
                    'token': 'another-secret', 'ok': True}
        safe = json.loads(run.safe_output(json.dumps(response).encode()))
        self.assertEqual(safe['lease']['duts'][0]['network']['password'], '[redacted]')
        self.assertEqual(safe['token'], '[redacted]')
        self.assertEqual(response['lease']['duts'][0]['network']['password'], 'sensitive')
        self.assertEqual(run.safe_output(b'ordinary stdout'), b'ordinary stdout')

    def test_junit_redaction_preserves_xml_structure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'results.xml'
            path.write_text('<testsuite><testcase><failure message="Default credentials: user / password">'
                            'Default credentials: user / password</failure></testcase></testsuite>')
            run.sanitize_artifact(path, ['password'])
            root = run.ET.parse(path).getroot()
            failure = root.find('testcase/failure')
            self.assertEqual(failure.attrib['message'], '[redacted]')
            self.assertEqual(failure.text, '[redacted]')

    def test_lease_rejects_missing_control_resources(self):
        lease = {'duts': [{'name': 'dut0', 'state': 'linux', 'uarts': dict.fromkeys(
            ['cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'], {}), 'usb': {'dut': {}},
            'network': {'address': '10.1.1.1', 'username': 'user'}}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'lease.json'
            run.write_json(path, lease)
            self.assertEqual(run.network_from_lease(path)[1]['address'], '10.1.1.1')
            del lease['duts'][0]['uarts']['probe-cli']
            run.write_json(path, lease)
            with self.assertRaises(run.Failure):
                run.network_from_lease(path)


if __name__ == '__main__':
    unittest.main()
