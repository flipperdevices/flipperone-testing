import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fone_testing.execution.qualification as run
from fone_testing.domains.firmware.contracts import check_prepare
from fone_testing.domains.networking.ethernet.contracts import check_iperf
from fone_testing.infrastructure.lab.contracts import network_from_lease
from fone_testing.reporting.evidence.sanitize import sanitize_artifact
from fone_testing.infrastructure.transports import commands as transport
import tarfile
from fone_testing.reporting.allure.workload_metrics import collect_measurements
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_tools import printed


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

    def test_partial_prepare_json_does_not_prevent_console_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            path = suite.output / 'prepared.json'
            path.write_text('{"password": "known-password", "partial":')
            with patch.dict(run.os.environ, environment, clear=True):
                suite.collect()
            self.assertFalse(path.exists())
            self.assertEqual(run.read_json(root / 'results/probe-evidence.json')['sessions'],
                             {'fone01': 'session-123'})
            self.assertFalse(run.complete(suite.results))
            self.assertEqual(suite.results[-1]['name'], 'preparation-evidence')

    def test_failed_dut_download_keeps_failure_report_without_partial_or_stale_archive(self):
        for failure in ('exit', 'timeout'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                suite, root, environment = self.collector(directory)
                suite.network = {'address': '192.0.2.10'}
                suite.remote_created = True
                archive = suite.output / 'dut-evidence.tar.gz'
                partial = suite.output / 'dut-evidence.tar.gz.partial'
                archive.write_bytes(b'stale archive')
                partial.write_bytes(b'stale partial')
                def transfer(*args, stdout, stderr, **kwargs):
                    self.assertFalse(archive.exists())
                    self.assertEqual(Path(stdout.name), partial)
                    stdout.write(b'incomplete gzip stream')
                    stderr.write(b'SSH connection lost\n')
                    if failure == 'timeout':
                        raise transport.subprocess.TimeoutExpired('ssh', 100)
                    return SimpleNamespace(returncode=255)
                with patch.dict(run.os.environ, environment, clear=True), \
                        patch.object(suite.shell, '_argv', return_value=['ssh']), \
                        patch.object(transport.subprocess, 'run', side_effect=transfer):
                    suite.collect()
                self.assertFalse(archive.exists())
                self.assertFalse(partial.exists())
                self.assertIn('SSH connection lost', (suite.output / 'collect.log').read_text())
                summary = run.read_json(suite.output / 'summary.json')
                self.assertEqual(summary['status'], 'failed')
                self.assertEqual(summary['phases'][-1]['name'], 'evidence')
                measured = collect_measurements(suite.output, root / 'native-results')
                self.assertEqual(measured['metrics'], [])
                self.assertTrue(measured['missing'])

    def test_successful_dut_download_becomes_final_only_after_transfer(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            suite.network = {'address': '192.0.2.10'}
            suite.remote_created = True
            archive = suite.output / 'dut-evidence.tar.gz'
            partial = suite.output / 'dut-evidence.tar.gz.partial'
            archive.write_bytes(b'stale archive')
            payload = io.BytesIO()
            with tarfile.open(fileobj=payload, mode='w:gz'):
                pass
            def transfer(*args, stdout, **kwargs):
                self.assertFalse(archive.exists())
                self.assertEqual(Path(stdout.name), partial)
                stdout.write(payload.getvalue())
                return SimpleNamespace(returncode=0)
            with patch.dict(run.os.environ, environment, clear=True), \
                    patch.object(suite.shell, '_argv', return_value=['ssh']), \
                    patch.object(transport.subprocess, 'run', side_effect=transfer):
                suite.collect()
            self.assertEqual(archive.read_bytes(), payload.getvalue())
            self.assertFalse(partial.exists())
            self.assertTrue(run.complete(suite.results))

    def test_collect_excludes_the_scenarios_directory(self):
        # Delivered scenario files and their request files never leave the lab with the evidence.
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            suite.network = {'address': '192.0.2.10'}
            suite.remote_created = True
            remote = root / 'remote'
            for name in ('results/x.json', 'scenarios/wifi.py', 'scenarios/fone-user-update-unit.service.json'):
                (remote / name).parent.mkdir(parents=True, exist_ok=True)
                (remote / name).write_text('{}')
            suite.remote = str(remote)
            recorded = []

            def download(argv, destination, label, timeout=100):
                recorded.append(argv)
                # The recorded tar options, run by this machine's tar over the stand-in tree.
                self.assertEqual(argv[:3], ['sudo', '-n', 'tar'])
                with Path(destination).open('wb') as stream:
                    subprocess.run(['tar', *argv[3:]], stdout=stream, check=True,
                                   env={**run.os.environ, 'COPYFILE_DISABLE': '1'})
            with patch.dict(run.os.environ, environment, clear=True), \
                    patch.object(suite.shell, 'download', side_effect=download):
                suite.collect()
            [argv] = recorded
            self.assertIn('--exclude=tools', argv)
            self.assertIn('--exclude=scenarios', argv)
            with tarfile.open(suite.output / 'dut-evidence.tar.gz') as archive:
                names = sorted(member.name for member in archive.getmembers())
            self.assertEqual([name for name in names if name not in ('.', './results')], ['./results/x.json'])

    def test_collector_without_dut_connection_removes_previous_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            archive = suite.output / 'dut-evidence.tar.gz'
            partial = suite.output / 'dut-evidence.tar.gz.partial'
            archive.write_bytes(b'stale archive')
            partial.write_bytes(b'stale partial')
            with patch.dict(run.os.environ, environment, clear=True):
                suite.collect()
            self.assertFalse(archive.exists())
            self.assertFalse(partial.exists())

    def test_early_failure_before_workloads_does_not_download_absent_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            suite, root, environment = self.collector(directory)
            suite.network = {'address': '192.0.2.10'}
            suite.results = [{'name':'smoke-and-tools','status':'failed','seconds':0,'error':'device failed'}]
            with patch.dict(run.os.environ, environment, clear=True), \
                    patch.object(transport.subprocess, 'run') as transfer:
                suite.collect()
            transfer.assert_not_called()
            self.assertFalse(run.complete(suite.results))
            self.assertFalse(any(row['name']=='evidence' for row in suite.results))

    def test_incomplete_run_is_never_success(self):
        results = [{'name': name, 'status': 'passed'} for name in run.REQUIRED_PHASES]
        self.assertTrue(run.complete(results))
        self.assertFalse(run.complete([]))
        self.assertFalse(run.complete(results[:-1]))
        results[2]['status'] = 'failed'
        self.assertFalse(run.complete(results))

    def test_summary_names_peak_smoke_and_records_real_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            suite = run.Suite(SimpleNamespace(output=directory, started_at=None, timeout_seconds=2700))
            suite.save_summary()
            summary = run.read_json(Path(directory) / 'summary.json')
        self.assertEqual(summary['workload_profile'], 'peak-smoke')
        self.assertEqual(summary['budgets']['controller_seconds'], 2700)
        self.assertEqual(summary['budgets']['required_remaining_before_cpu_seconds'], 11340)
        parameters = summary['workload_parameters']
        self.assertEqual(parameters['cpu']['seconds'], 120)
        self.assertEqual(parameters['memory']['vm_total_mib'], 512)
        self.assertEqual(parameters['memory']['memtester_mib'], 16)
        self.assertEqual(parameters['storage']['budget_seconds'], 60)
        self.assertEqual(parameters['storage']['size_mib'], 128)
        self.assertEqual(parameters['network']['seconds_per_direction'], 60)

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
        check_prepare(self.candidate, self.response)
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
                check_prepare(self.candidate, response)

    def test_prepare_requires_fo_lab_to_report_every_listed_profile(self):
        self.candidate['linux']['profiles'] = ['Desktop', 'Router', 'TV-Media-Box']
        with self.assertRaises(run.Failure):
            check_prepare(self.candidate, self.response)
        self.response['report']['steps'][0]['result']['profiles'] = ['Desktop']
        with self.assertRaises(run.Failure):
            check_prepare(self.candidate, self.response)
        self.response['report']['steps'][0]['result']['profiles'] = ['Desktop', 'Router', 'TV-Media-Box']
        check_prepare(self.candidate, self.response)

    def test_missing_or_duplicate_write_is_not_success(self):
        for writes in [[], self.response['report']['steps'] * 2]:
            response = copy.deepcopy(self.response)
            response['report']['steps'] = writes
            with self.assertRaises(run.Failure):
                check_prepare(self.candidate, response)

    def test_iperf_requires_real_traffic_in_both_summaries(self):
        complete = {'end': {side: {'bytes': 100, 'bits_per_second': 1000}
                            for side in ('sum_sent', 'sum_received')}}
        check_iperf(complete)
        for bad in [{}, {'error': 'connection refused'}, {'end': {'sum_sent': complete['end']['sum_sent']}}]:
            with self.assertRaises(run.Failure):
                check_iperf(bad)

    def test_iperf_short_partial_transfer_is_not_a_peak_smoke_pass(self):
        data = {'end': {side: {'bytes': 100, 'bits_per_second': 1000, 'seconds': 60.01}
                        for side in ('sum_sent', 'sum_received')}}
        check_iperf(data, minimum_seconds=59)
        for side in ('sum_sent', 'sum_received'):
            partial = copy.deepcopy(data)
            partial['end'][side]['seconds'] = 10
            with self.subTest(side=side), self.assertRaisesRegex(run.Failure, 'measurement interval'):
                check_iperf(partial, minimum_seconds=59)

    def test_network_requests_one_minute_in_each_direction_with_bounded_servers(self):
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(directory) / 'tools'
            fake_bundle(tools)
            suite = run.Suite(SimpleNamespace(output=directory, started_at=None, timeout_seconds=2700,
                                              tools_dir=str(tools)))
            suite.network = {'address': '192.0.2.10', 'username': 'user'}
            result = {'end': {side: {'bytes': 100, 'bits_per_second': 1000, 'seconds': 60}
                              for side in ('sum_sent', 'sum_received')}}
            reply = {'stage': 'network-server', 'status': 'pass', 'output': {'network-server.log': json.dumps(result)}}
            servers = []

            def start(argv, **kwargs):
                # The launcher's ready line, then its reply, as the background ssh writes them.
                kwargs['stdout'].write(b'{"event": "ready", "port": 5207}\n' + printed(reply))
                kwargs['stdout'].flush()
                servers.append(SimpleNamespace(poll=lambda: None, wait=lambda **kwargs: 0,
                                               terminate=lambda: None, stdin=Mock()))
                return servers[-1]
            with patch.object(transport.subprocess, 'Popen', side_effect=start), \
                    patch.object(suite.commands, 'run', return_value=SimpleNamespace(stdout=json.dumps(result))) as command:
                suite.dut.ethernet.transfer()
            self.assertEqual(command.call_count, 2)
            for call in command.call_args_list:
                argv = call.args[0]
                self.assertEqual(argv[argv.index('-t') + 1], '60')
                self.assertEqual(call.kwargs['timeout'], 85)
            self.assertNotIn('-R', command.call_args_list[0].args[0])
            self.assertIn('-R', command.call_args_list[1].args[0])
            # Each direction starts its own server, bounded to 100 s by its plan on stdin.
            self.assertEqual(len(servers), 2)
            for server in servers:
                planned, = json.loads(server.stdin.write.call_args.args[0])['commands']
                self.assertEqual(planned['timeout_seconds'], 100)

    def test_diagnostics_redact_nested_credentials_without_mutating_runtime(self):
        response = {'lease': {'duts': [{'network': {'password': 'sensitive', 'address': '10.1.1.1'}}]},
                    'token': 'another-secret', 'ok': True}
        safe = json.loads(transport.safe_output(json.dumps(response).encode()))
        self.assertEqual(safe['lease']['duts'][0]['network']['password'], '[redacted]')
        self.assertEqual(safe['token'], '[redacted]')
        self.assertEqual(response['lease']['duts'][0]['network']['password'], 'sensitive')
        self.assertEqual(transport.safe_output(b'ordinary stdout'), b'ordinary stdout')

    def test_junit_redaction_preserves_xml_structure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'results.xml'
            path.write_text('<testsuite><testcase><failure message="Default credentials: user / password">'
                            'Default credentials: user / password</failure></testcase></testsuite>')
            sanitize_artifact(path, ['password'])
            root = run.ET.parse(path).getroot()
            failure = root.find('testcase/failure')
            self.assertEqual(failure.attrib['message'], '[redacted]')
            self.assertEqual(failure.text, '[redacted]')

    def test_lease_rejects_missing_control_resources(self):
        lease = {'duts': [{'name': 'dut0', 'state': 'linux', 'uarts': dict.fromkeys(
            ['cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'], {}), 'usb': {'dut': {}},
            'network': {'address': '10.1.1.1', 'username': 'user'}}]}
        self.assertEqual(network_from_lease(lease)['address'], '10.1.1.1')
        del lease['duts'][0]['uarts']['probe-cli']
        with self.assertRaises(run.Failure):
            network_from_lease(lease)


if __name__ == '__main__':
    unittest.main()
