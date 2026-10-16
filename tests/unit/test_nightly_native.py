"""Execute the real pytest collection with a fake controller, never a real lease."""
import importlib.util
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from nightly import dut_runner, run


ROOT = Path(__file__).resolve().parents[2]
FAKE_CONTROLLER = r'''
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from nightly import run
import reporting.nightly

mode, output = sys.argv[1], Path(sys.argv[2])
output.mkdir(parents=True)
os.environ.pop('FO_LEASE', None)
os.environ.pop('FO_LOG_DIR', None)
os.environ['FO_SUITE'] = 'synthetic-nightly-framework'
os.environ['FO_REPORT_SUITE'] = 'synthetic-nightly-framework'
os.environ['GITHUB_RUN_ID'] = 'synthetic-local-preview'
candidate = output / 'candidate'
run.write_json(candidate / 'candidate.json', {'linux': {'expect': {'BUILD_ID': 'fake', 'kernel': 'fake', 'profile': 'fake'}}, 'mcu': {'sha256': 'e'*64, 'expect': {'rp2350_firmware_commit':'fake'}}})
run.write_json(candidate / 'provenance.json', {'kernel': {'revision': 'fake'}})

def inventory():
    i2c = [{'compatible': [name], 'driver': driver} for name, driver in
           [('nuvoton,nau8822', 'nau8822'), ('flipper,one-mcu', 'flipper-one-mcu')]]
    inputs = [{'name': name, 'driver': driver, 'events': ['event0']} for name, driver in
       [('Flipper One Buttons','flipper-one-input'), ('Flipper One Touchpad','flipper-one-input'),
        ('Flipper One Headset','flipper-one-input'), ('Flipper One Software Buttons','flipper-one-input'),
        ('Flipper One Haptic','flipper-one-haptic')]]
    return {'i2c': i2c, 'sound': [{'id': name, 'driver': 'asoc-simple-card', 'control': True,
           'playback': True, 'capture': True} for name in ('NAU8822','HDMI','DP0')],
       'ethernet_aliases': {'ethernet0': '/eth0', 'ethernet1': '/eth1'},
       'net': [{'of_path': '/eth0','driver':'rk_gmac-dwmac','phy_driver':'fake'},
               {'of_path': '/eth1','driver':'rk_gmac-dwmac','phy_driver':'fake'},
               {'driver':'mt7921u','phy80211':'phy0'}],
       'wifi':[{'driver':'mt7921u','usb_id':'0e8d:7961','phy':'phy0'}],
       'bluetooth':[{'driver':'btusb','usb_id':'0e8d:7961'}],
       'drm':[{'name':'card0','driver':'flipper_one_display','devnode':'/dev/dri/card0',
               'connectors':[{'status':'connected','modes':['256x144']}]},
              {'name':'renderD128','driver':'panfrost','devnode':'/dev/dri/renderD128'}],
       'input':inputs,
       'leds':[{'name':'flipper-one:rgb:'+name,'driver':'flipper-one-leds','colors':['red','green','blue']}
               for name in ('link','wifi','eth0','eth1')],
       'rtc':[{'driver':'rtc-hym8563','devnode':'/dev/rtc0','date':'2026-10-15'}],
       'ufs':[{'controller':{'driver':'ufshcd'},'state':'running','size':'123','devnode':'/dev/sda'}]}

class FakeSuite(run.Suite):
    def load_candidate(self):
        super().load_candidate()
        self.reporting.attach_json('Synthetic execution context', {
            'synthetic': True, 'physical_hardware_used': False, 'workloads_executed': False,
            'purpose': 'Framework and report validation with a fake controller and synthetic device inventory'})
    def event(self, name):
        with (self.output / 'fake-calls.jsonl').open('a') as stream:
            stream.write(json.dumps(name)+'\n')
    def validate_tools(self, revision): self.event('tools')
    def install_candidate(self):
        self.event('install')
        if mode in ('install-failed', 'maxfail'): raise run.Failure('Fake verified installation failed')
        self.network = {'address':'192.0.2.1','username':'fake'}
        run.write_json(self.output / 'prepared.json', {'ok':True,'report':{
            'ok':True,'manifest':self.candidate,'versions':{'mcu':self.candidate['mcu']['expect']},
            'steps':[{'name':'flash-mcu','result':{'verified':True,'sha256':'e'*64}}]}})
    def identity(self, expected, label):
        self.event(label)
        return {'boot_id':'unexpected' if mode == 'rebooted' and label == 'after-stress' else 'before'}
    def check_mcu_identity(self, **kwargs): self.event('mcu')
    def mcu_check(self, command, parser, *args, **kwargs):
        self.event('mcu-'+command)
        outputs = {
            'free': 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n',
            'uptime': 'Uptime: 0h1m40s\n',
            'power info': 'state: charged\nBAT.level: 90%\nBAT.voltage: 8000 mV\nBAT.NTC: 30.0C\nUSB.voltage: 5000 mV\ncharger.temperature: 35.0C\ncharger.enabled: 1\n',
            'desktop get_run_app': 'running app: cpu_app_start\n',
            'unit_tests': 'test_test_basic()\n..cb_basic()\n.nvm_basic()\n.clay_basic()\nConsumed: 50 ms\nStatus: PASSED\n',
        }
        text = outputs[command]
        if mode == 'mcu-failed' and command == 'unit_tests': text = text.replace('PASSED','FAILED')
        return parser(text, *args)
    def device_inventory(self, checkpoint):
        self.event(checkpoint+'-devices')
        value = inventory()
        if mode == 'missing-device': value['wifi'] = []
        return value
    def upload_tools(self, revision): self.event('upload-tools')
    def remaining(self, cap):
        return min(cap, 800) if mode == 'insufficient-budget' else super().remaining(cap)
    def remote_stage(self, name, *args, **kwargs):
        self.event(name)
        with (self.output / 'fake-commands.jsonl').open('a') as stream:
            stream.write(json.dumps({'stage': name, 'args': args, 'timeout': kwargs.get('timeout')})+'\n')
        with self.command_record(['fake-dut', name, *args], 'Synthetic '+name, kwargs.get('timeout',60)):
            if mode == 'interrupted' and name == 'cpu': raise KeyboardInterrupt()
        return SimpleNamespace(stdout=b'{}')
    def network_test(self, direction=None): self.event('network-'+str(direction))
    def reboot(self, *args): self.event('reboot'); return {'boot_id':'after'}
    def command(self, argv, label, **kwargs): self.event(label); return SimpleNamespace(returncode=0,stdout=b'{}')
    def collect(self):
        self.event('collect')
        self.finalized = True
        if mode == 'console-fault':
            self.results.append({'name':'console-faults','status':'failed','seconds':0,'error':'Fake kernel panic'})
        self.save_summary()
        path = self.output / 'summary.json'
        run.write_json(path, {**run.read_json(path), 'synthetic': True,
                             'scope': 'Framework validation only; no physical DUT or real workloads'})

run.Suite = FakeSuite
def measure(results, native_dir):
    (Path(results) / 'fake-measurements-called').write_text('yes')
    return {'metrics': [], 'diagnostics': {}, 'missing': ['fake measurements intentionally absent'],
            'attachments': [('Thermal graph', '<svg xmlns="http://www.w3.org/2000/svg"><text>Fake chart</text></svg>',
                             'image/svg+xml')]}
reporting.nightly.collect_measurements = measure
options = ['tests/nightly/test_linux.py', '-q', '-p', 'no:cacheprovider',
    '--nightly-candidate-dir', str(candidate), '--nightly-output', str(output),
    '--alluredir', str(output/'allure-results'), '--allure-no-capture', '--fo-workload-profile', 'fake-cpu120']
if mode == 'maxfail': options += ['--maxfail=1']
if mode == 'filtered': options += ['-k', 'test_tool_bundle_matches_selected_kernel']
code = pytest.main(options)
raise SystemExit(int(code))
'''


class NativeNightly(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('allure_pytest'), 'requires the pinned official allure-pytest adapter')
    def test_native_collection_failure_gates_and_cleanup(self):
        for mode in ('passed', 'install-failed', 'missing-device', 'console-fault', 'rebooted',
                     'interrupted', 'maxfail', 'filtered', 'insufficient-budget', 'mcu-failed'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'results'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, mode, str(output)],
                    cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(proc.returncode, 0 if mode == 'passed' else 2 if mode == 'interrupted' else 1,
                                 (proc.stdout + proc.stderr)[-7000:])
                summary = run.read_json(output / 'summary.json')
                checks = run.read_json(output / 'native-checks.json')['checks']
                calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
                self.assertEqual(calls[-1], 'collect')
                self.assertTrue((output / 'fake-measurements-called').is_file())
                native = [run.read_json(path) for path in (output / 'allure-results').glob('*-result.json')]
                self.assertTrue(all(row['stop'] >= row['start'] for row in native))
                self.assertFalse(any(row['name'] in run.REQUIRED_PHASES for row in native))
                self.assertEqual(summary['status'], 'passed' if mode == 'passed' else 'failed')
                if mode == 'passed':
                    self.assertEqual(len(checks), 93)
                    self.assertEqual(len(native), 93)
                    self.assertTrue(all(row['status'] == 'passed' for row in native))
                    self.assertEqual(sum(row['checkpoint'] in ('before','after-stress','after-reboot') for row in checks), 63)
                    self.assertEqual(calls.count('selftests'), 4)
                    self.assertEqual(calls.count('network-forward'), 1)
                    self.assertEqual(calls.count('network-reverse'), 1)
                    self.assertEqual([row['name'] for row in summary['phases']], list(run.REQUIRED_PHASES))
                    containers = [run.read_json(path) for path in (output / 'allure-results').glob('*-container.json')]
                    self.assertIn('image/svg+xml', json.dumps(containers))
                    cpu = next(row for row in native if row['name'] == 'test_cpu_stress_verification')
                    self.assertFalse(cpu.get('steps'), 'A single workload command must not become a redundant step')
                    commands = [json.loads(row) for row in (output / 'fake-commands.jsonl').read_text().splitlines()]
                    self.assertIn({'stage': 'cpu', 'args': ['--seconds', '120'], 'timeout': 160}, commands)
                    self.assertIn({'stage': 'memory', 'args': ['--memory', '16M', '--iterations', '1', '--timeout', '60'], 'timeout': 90}, commands)
                    self.assertIn({'stage': 'storage', 'args': ['--size-mib', '128', '--timeout', '60'], 'timeout': 90}, commands)
                elif mode == 'install-failed':
                    self.assertEqual(calls, ['tools', 'install', 'collect'])
                    self.assertEqual(sum(row['status'] == 'skipped' for row in native), 91)
                elif mode == 'mcu-failed':
                    self.assertIn('mcu-unit_tests', calls)
                    self.assertNotIn('cpu', calls)
                elif mode == 'missing-device':
                    self.assertNotIn('cpu', calls)
                elif mode == 'rebooted':
                    self.assertNotIn('reboot', calls)
                elif mode == 'interrupted':
                    cpu = next(row for row in summary['phases'] if row['name'] == 'cpu-stress')
                    self.assertEqual(cpu['status'], 'failed')
                    self.assertNotIn('memory', calls)
                    current = next(row for row in native if row['name'] == 'test_cpu_stress_verification')
                    self.assertIn(current['status'], ('failed', 'broken'))
                elif mode == 'console-fault':
                    self.assertTrue(any(row['status'] in ('failed', 'broken') for row in native))
                elif mode == 'maxfail':
                    self.assertEqual(calls, ['tools', 'install', 'collect'])
                    self.assertEqual(len(native), 2)
                    self.assertTrue((output / 'allure-results/fo-run.json').is_file())
                elif mode == 'filtered':
                    self.assertEqual(calls, ['tools', 'collect'])
                    self.assertFalse(run.complete(summary['phases']))
                elif mode == 'insufficient-budget':
                    self.assertIn('baseline', calls)
                    self.assertNotIn('cpu', calls)
                    self.assertNotIn('memory', calls)
                    cpu = next(row for row in summary['phases'] if row['name'] == 'cpu-stress')
                    self.assertEqual(cpu['status'], 'failed')

    def test_mcu_history_ids_are_stable_across_python_processes(self):
        histories = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'results'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(output)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                records = [run.read_json(p) for p in (output/'allure-results').glob('*-result.json')]
                histories.append({(r['fullName'], r['name']): r['historyId'] for r in records
                                  if 'test_mcu_runtime' in r['fullName']})
                self.assertEqual(len(histories[-1]), 6)
        self.assertEqual(histories[0], histories[1])

    def test_cli_uses_native_wrapper_and_html_is_default(self):
        for ci in (False, True):
            with self.subTest(ci=ci), mock.patch('reporting.run.main', return_value=7) as main:
                argv = ['--candidate-dir', '/tmp/candidate', '--output', '/tmp/results']
                if ci:
                    argv += ['--no-html']
                self.assertEqual(run.main(argv), 7)
                passed = main.call_args.args[0]
                self.assertEqual('--no-html' in passed, ci)
                self.assertIn(str(ROOT / 'tests/nightly/test_linux.py'), passed)
                self.assertIn('cpu120-c56f23067d78', passed)

    def test_each_selftest_accumulates_without_early_or_recovered_success(self):
        previous = {}
        for index, name in enumerate(dut_runner.SELFTESTS):
            result = {'status': 'pass', 'started_at': '2026-10-15T01:00:00Z',
                      'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1,
                      'tests': [{'test': name, 'returncode': 0, 'tap': {'cases': 1, 'failed': 0, 'skipped': 0}}]}
            previous = dut_runner.merge_selftest_result(previous, result, name)
            self.assertEqual(len(previous['tests']), index + 1)
            self.assertEqual(previous['status'], 'pass' if index == 3 else 'incomplete')
        duplicate = dut_runner.merge_selftest_result(previous, result, name)
        self.assertEqual(duplicate['status'], 'fail')
        result = {'status': 'fail', 'error': 'Failed TAP', 'started_at': '2026-10-15T01:00:00Z',
                  'finished_at': '2026-10-15T01:00:01Z', 'duration_seconds': 1}
        failed = dut_runner.merge_selftest_result({}, result, dut_runner.SELFTESTS[0])
        self.assertEqual(failed['status'], 'fail')
        self.assertEqual(failed['tests'][0]['status'], 'fail')
        for name in dut_runner.SELFTESTS[1:]:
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
            for name in dut_runner.SELFTESTS:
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
                for index, name in enumerate(dut_runner.SELFTESTS):
                    args = ['--output', str(output), 'selftests', '--selftest-dir', str(binaries), '--test', name]
                    self.assertEqual(dut_runner.main(args), 0)
                    aggregate = run.read_json(output / 'selftests.json')
                    self.assertEqual(len(aggregate['tests']), index + 1)
                    self.assertEqual(aggregate['status'], 'pass' if index == 3 else 'incomplete')
                self.assertEqual(invoked.call_count, 4)
                self.assertEqual(dut_runner.main(args), 1)
                self.assertEqual(invoked.call_count, 4)
                self.assertEqual(run.read_json(output / 'selftests.json')['status'], 'fail')
                self.assertEqual(len(list((output / 'selftest-attempts').glob('*.json'))), 5)


if __name__ == '__main__':
    unittest.main()
