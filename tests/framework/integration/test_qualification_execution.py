"""Execute the real pytest collection with a fake controller, never a real lease."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import pytest

import fone_testing.execution.qualification as run


ROOT = Path(__file__).resolve().parents[3]
FAKE_CONTROLLER = r'''
import hashlib, json, os, sys, time
from pathlib import Path
from types import SimpleNamespace
import pytest
import fone_testing.execution.qualification as run
from fone_testing.execution.nightly import main as nightly_main
from fone_testing.runtime.errors import ConnectionLost, LoadMonitoringFailed, RemovableStorageUnavailable
from fone_testing.execution.profiles import MCU_PROFILES
import fone_testing.reporting.allure.workload_metrics

mode, output = sys.argv[1], Path(sys.argv[2])
profile = sys.argv[3] if len(sys.argv) > 3 else 'qualification'
output.mkdir(parents=True)
os.environ.pop('FO_LEASE', None)
os.environ.pop('FO_LOG_DIR', None)
os.environ['FO_SUITE'] = 'synthetic-nightly-framework'
os.environ['FONE_REPORT_SUITE'] = 'synthetic-nightly-framework'
os.environ['GITHUB_RUN_ID'] = 'synthetic-local-preview'
os.environ['FONE_NIGHTLY_WIFI_OUTCOME'] = 'failure' if mode == 'wifi-setup-failed' else 'success'
os.environ['FONE_NIGHTLY_TOOLS_OUTCOME'] = 'failure' if mode == 'tools-build-failed' else 'success'
os.environ.pop('FONE_NIGHTLY_REMOVABLE_MOUNT', None)
if len(sys.argv) > 3 and profile != 'qualification-mcu':
    os.environ['FONE_NIGHTLY_REMOVABLE_MOUNT'] = '/mnt/test-sd'
candidate = output / 'candidate'
candidate_spec = {'mcu': {'sha256': 'e'*64, 'expect': {'rp2350_firmware_commit': 'fake'}},
                  'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '101', 'kernel': 'fake', 'profile': 'Desktop'}}}
if profile in MCU_PROFILES:
    candidate.mkdir(parents=True)
    uf2 = b'synthetic MCU image'
    (candidate / 'mcu-swd.uf2').write_bytes(uf2)
    (candidate / 'bundle.tar.zst').write_bytes(b'synthetic Linux bundle')
    candidate_spec['mcu']['sha256'] = hashlib.sha256(uf2).hexdigest()
run.write_json(candidate / 'candidate.json', candidate_spec)
run.write_json(candidate / 'provenance.json', {'kernel': {'revision': 'fake'}})

from tests.framework.fakes.device import inventory
from tests.framework.fakes.mcu import REPLIES, i2c_scan, uptime_reply
from tests.framework.fakes.wifi import FakeBroker
from tests.framework.fakes.workload_agent import MEMTESTER_OUTPUT
import fone_testing.infrastructure.equipment.mikrotik
from fone_testing.domains.networking.wifi.client import WifiClient, WifiConnection
from fone_testing.platforms.linux.client import LinuxIdentity
from fone_testing.domains.applications.operations import Applications, HelloAppCloseTimeout
from fone_testing.domains.profiles.operations import Profiles
import fone_testing.domains.networking.links.client as link_client

broker = FakeBroker(lambda event: (output / 'fake-calls.jsonl').open('a').write(json.dumps(event)+'\n'))
if mode == 'wifi-cleanup-failed': broker.fail_release = True
fone_testing.infrastructure.equipment.mikrotik.SSHTransport.from_environment = lambda: broker
def wifi_connect(self, *aps):
    self.context.event('wifi-connect')
    if mode == 'wifi-failed': raise run.Failure('Synthetic association failure')
    return tuple(WifiConnection(ap.ssid, ap.security, ap.band, ap.bssid, 'wlan0', '172.31.250.10', 36 if ap.band == '5ghz' else 1, 0.01, 'passed', True) for ap in aps)
WifiClient._scenario = wifi_connect

from fone_testing.domains.networking.wifi.client import (InterruptedTransfer, LinkInterruption, PayloadTransfer,
                                                         reference_digests)
def wifi_transfer(self, ap):
    self.context.event('wifi-transfer')
    connection = WifiConnection(ap.ssid, ap.security, ap.band, ap.bssid, 'wlan0', '172.31.250.10', 36 if ap.band == '5ghz' else 1, 0.01, 'passed', True)
    # Real reference digests of two different nonces, so the product assertions compare real values.
    first, second = (PayloadTransfer(nonce, '172.31.250.10', 262144, 262144, *reference_digests(nonce), *reference_digests(nonce))
                     for nonce in ('a' * 32, 'b' * 32))
    return InterruptedTransfer(connection, first, LinkInterruption('0', 0.5, 5.0, 0), connection, second)
WifiClient.transfer_across_interruption = wifi_transfer

def application_observation(self, action, port=8899):
    self.context.event('functional-app-' + action)
    if action == 'apps-lifecycle' and mode == 'hello-close-timeout':
        raise HelloAppCloseTimeout('Close input did not terminate the hosted Hello World app')
    observations = {
        'ipc': {'reply': 'not processed' if mode == 'functional-application-failed' else 'ok flipctl',
                'service_active': 'active'},
        'frame': {'width': 256, 'height': 144, 'bytes': 36864, 'distinct_greys': 3},
        'apps-remove': {'discovered': [{'name': 'QA discovery fixture', 'shipped': False}],
                        'remove': {'ok': True}, 'listed_after': False, 'file_removed': True,
                        'data_removed': True, 'cache_removed': True,
                        'neighbor_preserved': True, 'executed_during_discovery': False},
        'apps-unknown': {'answers': {action: {'ok': False, 'said': 'no such app'}
                                    for action in ('run', 'remove')}, 'inventory_unchanged': True},
        'apps-lifecycle': {'install': {'ok': True}, 'launch': {'ok': True}, 'hosted_pids': [1234],
                           'frame': {'distinct_greys': 3}, 'running_uninstall_refused': {'ok': False},
                           'closed_via_input': True, 'remove': {'ok': True}, 'files_removed': True,
                           'inventory_restored': True, 'isolated_instance_stopped': True},
        'mediabox': {'profile_origin': '@TV-Media-Box_101_stock', 'displays': ['card2-HDMI-A-1'],
                     'alive_samples': [{'unit': 'active', 'kodi_running': True}] * 3,
                     'stopped': {'unit': 'inactive', 'kodi_running': False},
                     'restarted_samples': [{'unit': 'active', 'kodi_running': True}] * 3},
    }
    return observations[action]

def profile_observation(self, action):
    self.context.event('functional-profile-' + action)
    if action == 'profile-lifecycle':
        return {'created': {'UUID': 'original'}, 'renamed': {'UUID': 'original'},
                'saved': {'Flags': 'readonly', 'Parent UUID': 'original', 'UUID': 'restore-point'},
                'restored': {'Parent UUID': 'restore-point', 'UUID': 'restored'},
                'restored_contents': 'wrong contents' if mode == 'functional-profile-failed' else 'before snapshot\n',
                'boot_entries': ['created.conf'], 'renamed_entries': ['renamed.conf'], 'leftovers': []}
    assert action == 'linux-update'
    return {'updated_origin': '@Desktop_101_stock', 'expected_origin': '@Desktop_101_stock',
            'old_origin': '@Desktop_100_stock', 'updated_build': '101', 'expected_build': '101',
            'after': {'UUID': 'updated-root', 'Parent UUID': 'target-stock'},
            'target_stock': {'UUID': 'target-stock'}, 'before': {'UUID': 'original-root'},
            'config': 'preserve configuration\n', 'system_change_dropped': True,
            'rollback_origin': '@Desktop_100_stock', 'rollback_build': '100', 'old_build': '100',
            'rollback': {'UUID': 'original-root'}, 'rollback_config': 'preserve configuration\n',
            'rollback_system': 'discard forced system changes\n',
            'boot_entries': ['updated.conf'], 'rollback_entries': ['original.conf']}

def network_topology(path, kind):
    if mode == 'functional-network-setup-failed' and kind == 'usb':
        raise ValueError('Synthetic missing reserved USB peer')
    return {'synthetic': True, 'kind': kind}

def network_observation(self, kind):
    self.context.event('functional-network-' + kind)
    assert self.topology['synthetic'] is True and self.topology['kind'] == kind
    return {'synthetic': True, 'status': 'passed'}

# Replace resource I/O only. The real product fixtures, case bodies, assertions,
# phase guards and reporting still execute; no live application or peer is used.
Applications.observe = application_observation
Profiles.observe = profile_observation
link_client.load_topology = network_topology
link_client.NetworkLinks.verify = network_observation
link_client.AccessPoint.clear_fallback = lambda self: None
link_client.AccessPoint.set_country = lambda self, code: None
link_client.AccessPoint.serve_2ghz = lambda self: None
link_client.AccessPoint.started = lambda self, band=None, timeout=90: {
    'services': {'router-lan-bridge': 'active', 'router-ap-5g': 'failed', 'router-ap-2g': 'active'},
    'bridge': ['br-lan UP 192.168.50.1/24'], 'country': '00', 'devices': [], 'radios': [],
    'access_points': [{'interface': 'wlan0', 'type': 'AP', 'bssid': '02:00:00:00:00:01',
                       'channel': 36 if band == '5ghz' else 6, 'frequency': 5180 if band == '5ghz' else 2437,
                       'ssid': 'FlipperOne_' + ('5' if band == '5ghz' else '2') + 'GHz_test', 'band': band}]}

class FakeSuite(run.Suite):
    def __init__(self, args):
        super().__init__(args)
        self.commands.run = self.command
        self.mcu_started = time.monotonic()
        if self.profile not in MCU_PROFILES:
            self.dut.firmware.install_candidate = self.install_candidate
        if getattr(args, 'prepared_dir', None):
            self.runtime_state = 'linux'
            os.environ['FO_LEASE'] = str(Path(args.prepared_dir) / 'lease.json')
            if mode == 'other-lease':
                current = run.read_json(Path(os.environ['FO_LEASE']))
                current['lease'] = 'another-lease'
                os.environ['FO_LEASE'] = str(self.output / 'lease.json')
                run.write_json(Path(os.environ['FO_LEASE']), current)
        self.dut.linux.identity = lambda label: self.identity(self.expected, label)
        self.dut.boot.reboot = self.reboot
        self.dut.firmware.identity = self.check_mcu_identity
        self.dut.firmware.interconnect = self.interconnect
        self.dut.mcu._check = self.mcu_check
        self.dut.hardware.snapshot = self.device_inventory
        self.dut.workloads.validate_bundle = self.validate_tools
        self.dut.workloads.install = self.upload_tools
        self.dut.workloads._stage = self.remote_stage
        self.dut.ethernet.transfer = self.network_test
        self.tools_available = False
        self.baseline_available = False
        self.thermal_fault = False
        self.current_boot = 'before'
        self.reboot_attempts = 0
    def load_candidate(self):
        super().load_candidate()
        self.reporting.attach_json('Synthetic execution context', {
            'synthetic': True, 'physical_hardware_used': False, 'workloads_executed': False,
            'purpose': 'Framework and report validation with a fake controller and synthetic device inventory'})
    def event(self, name):
        with (self.output / 'fake-calls.jsonl').open('a') as stream:
            stream.write(json.dumps(name)+'\n')
    def validate_tools(self, revision):
        self.event('tools')
        if mode == 'tools-failed': raise run.Failure('Synthetic tool validation failure')
    def install_candidate(self):
        self.event('install')
        if mode in ('install-failed', 'maxfail'): raise run.Failure('Fake verified installation failed')
        self.network = {'address':'192.0.2.1','username':'fake'}
        self.runtime_state = 'linux'
        run.write_json(self.output / 'prepared.json', {'ok':True,'report':{
            'ok':True,'manifest':self.candidate,'versions':{'mcu':self.candidate['mcu']['expect']},
            'steps':[{'name':'flash-mcu','result':{'verified':True,'sha256':'e'*64}}]}})
    def identity(self, expected, label):
        assert self.runtime_state == 'linux', 'Linux identity queried while CPU is off'
        self.event(label)
        if mode == 'rebooted' and label in ('after-stress', 'before-reboot'):
            self.current_boot = 'unexpected'
        boot = self.current_boot
        build = 'unexpected' if mode == 'linux-identity-failed' and label in ('before', 'mcu-units-start') else '101'
        if mode == 'planned-identity-failed' and label in ('before-reboot', 'before-usb-reboot'):
            build = 'other-build'
        if mode == 'wrong-live-functional-identity' and label == 'functional-test_flipctl_ipc':
            build = 'another-live-build'
        return LinuxIdentity(build, 'fake', 'Desktop', 'aarch64', boot)
    def check_mcu_identity(self, **kwargs):
        if kwargs.get('checkpoint') == 'mcu-standalone': assert self.runtime_state == 'mcu-standalone'
        self.event('mcu')
        if str(kwargs.get('checkpoint', '')).startswith('functional-'):
            self.event('functional-mcu-' + kwargs['checkpoint'].removeprefix('functional-'))
        if mode == 'candidate-identity-failed': raise AssertionError('Synthetic MCU identity mismatch')
    def interconnect(self, action, checkpoint='before'):
        assert self.runtime_state == 'linux'
        self.event('interconnect-' + action)
        if mode == 'interconnect-failed': raise run.Failure('Synthetic I2C exchange failure')
        return {'protocol_version': 1, 'register_values': [0, 0xf800], 'restored': True}
    def mcu_check(self, command, parser, *args, **kwargs):
        self.event('mcu-'+command)
        outputs = {
            'free': 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n',
            'uptime': uptime_reply(self.mcu_started),
            'power info': 'state: charged\nBAT.level: 90%\nBAT.voltage: 8000 mV\nBAT.NTC: 30.0C\nUSB.voltage: 5000 mV\ncharger.temperature: 35.0C\ncharger.enabled: 1\n',
            'desktop get_run_app': 'running app: cpu_app_start\n',
            'unit_tests': 'test_test_basic()\n..cb_basic()\n.nvm_basic()\n.clay_basic()\nConsumed: 50 ms\nStatus: PASSED\n',
            **REPLIES,
        }
        text = outputs[command]
        if mode == 'known-hardware-failures' and command == 'i2c search main':
            text = i2c_scan('main', {0x20, 0x22, 0x55, 0x6b})
        if mode == 'bus-device-missing' and command == 'i2c search main':
            text = i2c_scan('main', {0x20, 0x22, 0x47, 0x6b})
        standalone = kwargs.get('checkpoint') == 'mcu-standalone'
        if standalone: assert self.runtime_state == 'mcu-standalone'
        if standalone and command == 'desktop get_run_app' and mode != 'standalone-desktop-failed':
            text = 'no app is running\n'
        if standalone and mode == 'standalone-power-failed' and command == 'power info':
            text = text.replace('8000 mV', '0 mV')
        if mode == 'mcu-failed' and command == 'unit_tests': text = text.replace('PASSED','FAILED')
        if kwargs.get('checkpoint', 'before') in ('before', 'mcu-before'):
            if mode == 'mcu-power-failed' and command == 'power info': text = text.replace('8000 mV', '0 mV')
            if mode == 'uptime-failed' and command == 'uptime': text = 'no uptime response'
            if mode == 'one-skipped' and command == 'desktop get_run_app': pytest.skip('Synthetic optional skip')
        return parser(text, *args)
    def device_inventory(self, checkpoint):
        self.event(checkpoint+'-devices')
        value = inventory()
        if mode == 'missing-device': value['wifi'] = []
        if mode == 'typec-fixed':
            next(cell for cell in value['mcu_functions'] if cell['name'] == 'flipper-one-typec')['driver'] = 'flipper-one-typec'
        if mode == 'led-failed' and checkpoint == 'before': value['leds'][0]['colors'] = ['red', 'green']
        return value
    def upload_tools(self, revision):
        self.validate_tools(revision)
        self.event('upload-tools')
        self.tools_available = True
    def remaining(self, cap):
        return min(cap, 800) if mode == 'insufficient-budget' else super().remaining(cap)
    def remote_stage(self, name, *args, **kwargs):
        assert self.runtime_state == 'linux', 'Linux workload started while CPU is off'
        self.event('admit-' + name)
        if not self.tools_available: raise run.Failure('Actual staged tools are unavailable')
        if name != 'baseline' and not self.baseline_available:
            raise run.Failure('Actual successful on-device baseline is unavailable')
        if self.thermal_fault and name not in ('baseline', 'final-check'):
            raise LoadMonitoringFailed('Current thermal sample remains unsafe')
        self.event(name)
        with (self.output / 'fake-commands.jsonl').open('a') as stream:
            stream.write(json.dumps({'stage': name, 'args': args, 'timeout': kwargs.get('timeout'),
                                     'request': kwargs.get('request'),
                                     'commands': [command['argv'] for command in kwargs.get('commands') or ()]})+'\n')
        with self.commands.record(['fake-dut', name, *args], 'Synthetic '+name, kwargs.get('timeout',60)):
            if mode == 'interrupted' and name == 'cpu': raise KeyboardInterrupt()
            if mode == 'baseline-failed' and name == 'baseline': raise run.Failure('Synthetic baseline failure')
            if mode == 'cpu-failed' and name == 'cpu': raise run.Failure('Synthetic CPU computation failure')
            if mode == 'ufs-failed' and name == 'storage': raise run.Failure('Synthetic UFS CRC32C failure')
            if mode == 'removable-failed' and name == 'storage-removable':
                raise run.Failure('Synthetic removable CRC32C failure')
            if mode == 'load-monitor-failed' and name == 'cpu':
                self.thermal_fault = True
                raise LoadMonitoringFailed('Synthetic thermal limit')
            if (mode == 'ssh-lost-after-reboot' and name == 'final-check'
                    and (kwargs.get('request') or {}).get('expected_boot_id')):
                raise ConnectionLost('Synthetic lost DUT SSH')
            if mode == 'expired-after-cpu' and name == 'cpu': self.deadline = 0
        if name == 'baseline': self.baseline_available = True
        if name == 'memory':
            # The host judges the memtester pass from the output the plan returns.
            return {'status': 'pass', 'output': {'memory.log': MEMTESTER_OUTPUT}}
        if name == 'storage':
            return {'reference': {'boot_id': self.current_boot, 'sha256': 'a' * 64, 'size_mib': 128,
                                  'filesystem_uuid': 'fake-ufs', 'filesystem_root': '/@linux', 'inode': 42}}
        if name == 'storage-after-reboot':
            assert args == ()
            assert kwargs.get('request') == {'expected_boot_id': self.current_boot, 'expected_sha256': 'a' * 64,
                                             'expected_uuid': 'fake-ufs', 'expected_fsroot': '/@linux',
                                             'expected_inode': 42, 'size_mib': 128,
                                             'reference_name': '.storage-reference.bin'}
        if name == 'storage-removable':
            if mode == 'missing-sd':
                raise RemovableStorageUnavailable('Synthetic SD card is absent')
            assert args == ()
            assert kwargs.get('request') in (None, {'storage_root': '/mnt/test-sd'})
        return SimpleNamespace(stdout=b'{}')
    def network_test(self, direction=None): self.event('network-'+str(direction))
    def reboot(self, expected, old_boot):
        self.event('reboot')
        self.event('reboot-from-' + old_boot)
        assert old_boot == self.current_boot
        self.reboot_attempts += 1
        if mode == 'reboot-failed' and self.reboot_attempts == 1:
            raise run.Failure('Synthetic first reboot did not return')
        if not (mode == 'usb-reboot-unchanged' and self.reboot_attempts == 2):
            self.current_boot = 'after-' + str(self.reboot_attempts)
        return LinuxIdentity(expected['BUILD_ID'], expected['kernel'], expected['profile'], 'aarch64', self.current_boot)
    def command(self, argv, label, **kwargs):
        if argv[:2] == ['fo', 'state']:
            state = argv[3]
            if profile in MCU_PROFILES and state == 'mcu-standalone':
                assert self.runtime_state == 'linux'
            self.event('state-' + state)
            self.runtime_state = state
            if mode == 'standalone-prepare-failed' and state == 'mcu-standalone':
                raise run.Failure('Synthetic standalone transition failure')
            if mode == 'linux-return-failed' and state == 'linux':
                raise run.Failure('Synthetic Linux return failure')
            response = {'ok': True, 'report': {'ok': True, 'state': state}}
            if mode == 'standalone-wrong-state' and state == 'mcu-standalone':
                response['report']['state'] = 'mcu'
            run.write_json(Path(argv[argv.index('--report') + 1]), response)
            lease = {'lease': 'synthetic-shared-lease', 'duts': [{'name': 'dut0', 'place': 'fone01', 'kind': 'probe', 'state': state,
                'uarts': {**dict.fromkeys(['cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'], {}),
                          'hdmi-rx': {'path': '/dev/fo/fone01/hdmi-rx', 'baud': 57600}},
                'usb': {'dut': {}}, 'network': {'address': '192.0.2.2', 'username': 'fake'}}]}
            os.environ['FO_LEASE'] = str(self.output / 'lease.json')
            run.write_json(Path(os.environ['FO_LEASE']), lease)
        elif profile in MCU_PROFILES and argv[:2] == ['fo', 'upload']:
            assert Path(argv[2]).name in ('mcu-swd.uf2', 'bundle.tar.zst')
            self.event(label)
        elif profile in MCU_PROFILES and argv[:2] == ['fo', 'prepare']:
            manifest = run.read_json(Path(argv[argv.index('--manifest') + 1]))
            assert manifest == self.candidate and 'linux' in manifest
            assert argv[argv.index('--state') + 1] == 'linux'
            if mode == 'install-failed':
                self.event(label)
                raise run.Failure('Synthetic fo prepare failure')
            self.runtime_state = 'linux'
            lease = run.read_json(Path(os.environ['FO_LEASE']))
            lease['duts'][0]['state'] = self.runtime_state
            run.write_json(Path(os.environ['FO_LEASE']), lease)
            run.write_json(Path(argv[argv.index('--report') + 1]), {'ok': True, 'report': {
                'ok': True, 'state': 'linux', 'manifest': manifest,
                'versions': {'mcu': manifest['mcu']['expect'], 'linux': manifest['linux']['expect']},
                'steps': [{'name': 'flash-mcu', 'result': {'verified': True, 'sha256': manifest['mcu']['sha256']}},
                          {'name': 'flash-linux', 'result': {'verified': True, 'sha256': manifest['linux']['sha256']}}],
            }})
            self.event(label)
        else:
            self.event(label)
        return SimpleNamespace(returncode=0,stdout=b'{}')
    def collect(self):
        self.event('collect')
        self.finalized = True
        if mode == 'console-fault':
            self.results.append({'name':'console-faults','status':'failed','seconds':0,'error':'Fake kernel panic'})
        self.save_summary()
    def save_summary(self):
        super().save_summary()
        path = self.output / 'summary.json'
        run.write_json(path, {**run.read_json(path), 'synthetic': True,
                             'scope': 'Framework validation only; no physical DUT or real workloads'})

pytest.register_assert_rewrite('fone_testing.pytest_plugin.qualification')
import fone_testing.pytest_plugin.qualification as qualification_adapter
from tests.framework.fakes.full_product import install as install_full_product_io
install_full_product_io(FakeSuite, mode)
qualification_adapter.Suite = FakeSuite
def measure(results, native_dir):
    (Path(results) / 'fake-measurements-called').write_text('yes')
    return {'metrics': [], 'diagnostics': {}, 'missing': ['fake measurements intentionally absent'],
            'attachments': [('Thermal graph', '<svg xmlns="http://www.w3.org/2000/svg"><text>Fake chart</text></svg>',
                             'image/svg+xml')]}
fone_testing.reporting.allure.workload_metrics.collect_measurements = measure
options = ['-c', 'pyproject.toml', '.', '--fone-profile', profile, '-q', '-p', 'no:cacheprovider',
    '--nightly-candidate-dir', str(candidate), '--nightly-output', str(output),
    '--alluredir', str(output/'allure-results'), '--allure-no-capture', '--fone-workload-profile', 'fake-cpu120']
if len(sys.argv) > 4:
    options += ['--nightly-prepared-dir', sys.argv[4]]
if mode == 'maxfail': options += ['--maxfail=1']
if mode == 'filtered':
    options += ['-k', 'test_prepared_mcu_identity' if profile == 'qualification-mcu'
                else 'test_tool_bundle_matches_selected_kernel']
if mode in ('type-functional', 'type-nonfunctional'):
    options += ['-m', mode.removeprefix('type-')]
if mode == 'filtered-case': options += ['-k', 'not (TestControlsInitialization and test_rgb_led_initialized and link and before)']
class Faults:
    def pytest_runtest_teardown(self, item):
        if mode == 'provider-teardown-failed' and item.originalname == 'test_mcu_uptime_baseline':
            raise run.Failure('Synthetic provider cleanup failure')
        if mode == 'last-teardown-failed' and item.originalname == 'test_invalid_package_rejection_and_recovery':
            raise run.Failure('Synthetic final cleanup failure')
code = pytest.main(options, plugins=[Faults()])
raise SystemExit(int(code))
'''


class NativeNightly(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('allure_pytest'), 'requires the pinned official allure-pytest adapter')
    def test_native_collection_failure_gates_and_cleanup(self):
        for mode in ('passed', 'install-failed', 'missing-device', 'console-fault', 'rebooted',
                     'interrupted', 'maxfail', 'filtered', 'insufficient-budget', 'mcu-failed',
                     'wifi-failed', 'wifi-cleanup-failed', 'mcu-power-failed', 'led-failed',
                     'uptime-failed', 'baseline-failed', 'reboot-failed', 'one-skipped',
                     'filtered-case', 'provider-teardown-failed', 'tools-failed',
                     'wifi-setup-failed', 'tools-build-failed', 'cpu-failed',
                     'load-monitor-failed', 'ssh-lost-after-reboot', 'last-teardown-failed',
                     'expired-after-cpu', 'standalone-prepare-failed', 'standalone-wrong-state',
                     'standalone-desktop-failed', 'standalone-power-failed', 'linux-return-failed',
                     'known-hardware-failures', 'typec-fixed', 'bus-device-missing', 'candidate-identity-failed', 'linux-identity-failed',
                     'planned-identity-failed', 'usb-reboot-unchanged',
                     'hello-close-timeout', 'functional-application-failed', 'functional-profile-failed',
                     'functional-network-setup-failed', 'wrong-live-functional-identity'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'results'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, mode, str(output)],
                    cwd=ROOT, capture_output=True, text=True, timeout=45)
                expected_pass = mode in ('passed', 'wifi-setup-failed', 'known-hardware-failures', 'hello-close-timeout')
                self.assertEqual(proc.returncode, 0 if expected_pass else 2 if mode == 'interrupted' else 1,
                                 (proc.stdout + proc.stderr)[-7000:])
                summary = run.read_json(output / 'summary.json')
                checks = run.read_json(output / 'native-checks.json')['checks']
                calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
                self.assertEqual(calls[-1], 'collect')
                self.assertTrue((output / 'fake-measurements-called').is_file())
                native = [run.read_json(path) for path in (output / 'allure-results').glob('*-result.json')]
                self.assertTrue(all(row['stop'] >= row['start'] for row in native))
                self.assertFalse(any(row['name'] in run.REQUIRED_PHASES for row in native))
                self.assertEqual(summary['status'], 'passed' if expected_pass else 'failed')
                if mode == 'passed':
                    self.assertEqual(len(checks), 262)
                    self.assertEqual(len(native), 262)
                    # The only cases not passed are the expected failures of a reported defect.
                    known = [row for row in native if row['status'] != 'passed']
                    self.assertEqual(len(known), 3)
                    for row in known:
                        self.assertEqual(row['status'], 'skipped')
                        self.assertIn('flipperone-project#83', row['statusDetails']['message'])
                        self.assertIn('issues/83', json.dumps(row['links']))
                    self.assertEqual(sum(row['status'] == 'xfailed' for row in checks), 3)
                    self.assertTrue(all(row['fullName'].startswith(('tests.product.', 'tests.support.')) for row in native))
                    self.assertFalse(any('_fone_profile_case' in json.dumps(row.get('parameters', [])) for row in native))
                    identities = {}
                    for row in native:
                        identities.setdefault(row['fullName'], set()).add(row['testCaseId'])
                    self.assertTrue(all(len(values) == 1 for values in identities.values()))
                    audio = [row for row in native if row['fullName'].endswith('#test_analog_audio_initialized')]
                    self.assertEqual(len(audio), 3)
                    self.assertEqual(len({row['historyId'] for row in audio}), 3)
                    self.assertEqual(audio[0]['fullName'],
                                     'tests.product.audio.test_initialization.TestAudioInitialization#test_analog_audio_initialized')
                    for checkpoint in ('before', 'after-stress', 'after-reboot'):
                        self.assertEqual(calls.count(checkpoint + '-devices'), 1)
                    hardware = [row for row in native if {'name': 'suite', 'value': 'Hardware'} in row['labels']]
                    self.assertEqual(len(hardware), 181)
                    for checkpoint in ('before', 'after-stress', 'after-reboot'):
                        self.assertEqual(sum({'name': 'checkpoint', 'value': repr(checkpoint)} in row['parameters']
                                             for row in hardware), 59)
                    self.assertEqual(calls.count('selftests'), 4)
                    self.assertEqual(calls.count('reboot'), 2)
                    self.assertIn('reboot-from-before', calls)
                    self.assertIn('reboot-from-after-1', calls)
                    self.assertEqual(calls.count('network-forward'), 1)
                    self.assertEqual(calls.count('network-reverse'), 1)
                    self.assertEqual(calls.count('wifi-acquire'), 10)
                    self.assertEqual(calls.count('wifi-release'), 10)
                    self.assertEqual(calls.count('wifi-connect'), 10)
                    self.assertEqual(calls.count('wifi-transfer'), 1)
                    functional = [row for row in checks if row['phase'] == 'functional-features']
                    self.assertEqual(len(functional), 18)
                    for row in functional:
                        name = row['nodeid'].split('::')[-1].split('[')[0]
                        self.assertIn('functional-' + name, calls)
                        self.assertIn('functional-mcu-' + name, calls)
                    self.assertEqual(sum(call.startswith('functional-app-') for call in calls), 6)
                    self.assertEqual(sum(call.startswith('functional-profile-') for call in calls), 2)
                    self.assertIn('functional-network-usb', calls)
                    self.assertIn('functional-network-ap', calls)
                    wifi = [row for row in native if '.TestWifiConnectivity#' in row['fullName']]
                    self.assertEqual(len(wifi), 8)
                    for row in wifi:
                        labels = {(label['name'], label['value']) for label in row['labels']}
                        self.assertTrue({('component', 'Wi-Fi'), ('suite', 'Connectivity'),
                                         ('test_level', 'Integration'), ('execution', 'Automated')} <= labels)
                    self.assertEqual([row['name'] for row in summary['phases']], list(run.REQUIRED_PHASES))
                    containers = [run.read_json(path) for path in (output / 'allure-results').glob('*-container.json')]
                    self.assertIn('image/svg+xml', json.dumps(containers))
                    cpu = next(row for row in native if row['fullName'].endswith('#test_cpu_stress_verification'))
                    self.assertTrue(cpu.get('steps'))
                    self.assertEqual(cpu['name'], 'Verify CPU computation under stress')
                    self.assertEqual(cpu['steps'][0]['name'], 'Run the CPU computation workload')
                    for row in native:
                        labels = {label['name']: label['value'] for label in row['labels']}
                        self.assertIn(labels['test_scope'], ('product', 'support'))
                        if labels['test_scope'] == 'product':
                            self.assertTrue(all(labels.get(field) for field in ('component', 'suite', 'test_level')))
                    self.assertEqual(sum(any(label == {'name': 'test_scope', 'value': 'support'}
                                             for label in row['labels']) for row in native), 5)
                    standalone = [row for row in checks if row['checkpoint'] == 'mcu-standalone']
                    self.assertEqual(len(standalone), 11)
                    self.assertEqual(calls.count('mcu-power info'), 3)
                    self.assertEqual(calls.count('mcu-dmesg'), 3)
                    stop, start = calls.index('state-mcu-standalone'), calls.index('state-linux')
                    self.assertLess(stop, start)
                    self.assertLess(start, calls.index('cpu'))
                    self.assertIn('mcu-unit_tests', calls[stop:start])
                    self.assertEqual(calls[stop:start].count('mcu-uptime'), 2)
                    commands = [json.loads(row) for row in (output / 'fake-commands.jsonl').read_text().splitlines()]
                    self.assertIn({'stage': 'cpu', 'args': [], 'timeout': 160, 'request': None,
                                   'commands': [['stress-ng', '--cpu', '0', '--cpu-method', 'all', '--verify',
                                                 '--timeout', '120s', '--metrics-brief']]}, commands)
                    self.assertIn({'stage': 'memory', 'args': [], 'timeout': 90, 'request': None,
                                   'commands': [['stress-ng', '--vm', '2', '--vm-bytes', '512M', '--vm-keep',
                                                 '--vm-method', 'all', '--verify', '--abort', '--timeout', '45s',
                                                 '--metrics-brief'],
                                                ['memtester', '16M', '1']]}, commands)
                    self.assertIn({'stage': 'storage', 'args': [], 'timeout': 90,
                                   'request': {'size_mib': 128, 'timeout': 60, 'retain_reference': True,
                                               'reference_name': '.storage-reference.bin'},
                                   'commands': []}, commands)
                    self.assertLess(calls.index('storage'), calls.index('reboot'))
                    self.assertLess(calls.index('reboot'), calls.index('storage-after-reboot'))
                    self.assertIn('storage-removable', calls)
                elif mode == 'install-failed':
                    self.assertEqual(calls[-2:], ['install', 'collect'])
                    self.assertEqual(len(checks), 2)  # preflight and failed installation only
                    self.assertNotIn('mcu-unit_tests', calls)
                elif mode == 'mcu-failed':
                    self.assertIn('mcu-unit_tests', calls)
                    self.assertIn('cpu', calls)
                    self.assertEqual(sum(row['status'] == 'skipped' for row in checks), 0)
                elif mode in ('wifi-failed', 'wifi-cleanup-failed'):
                    self.assertIn('wifi-release', calls)
                    self.assertEqual(calls.count('selftests'), 4)
                    self.assertIn('reboot', calls)
                elif mode == 'missing-device':
                    self.assertIn('cpu', calls)
                    self.assertIn('reboot', calls)
                elif mode == 'rebooted':
                    self.assertIn('before-reboot', calls)
                    self.assertIn('reboot', calls)
                elif mode == 'interrupted':
                    cpu = next(row for row in summary['phases'] if row['name'] == 'cpu-stress')
                    self.assertEqual(cpu['status'], 'failed')
                    self.assertNotIn('memory', calls)
                    current = next(row for row in native if row['fullName'].endswith('#test_cpu_stress_verification'))
                    self.assertIn(current['status'], ('failed', 'broken'))
                elif mode == 'console-fault':
                    self.assertTrue(any(row['status'] in ('failed', 'broken') for row in native))
                elif mode == 'maxfail':
                    self.assertEqual(calls, ['tools', 'install', 'collect'])
                    self.assertEqual(len(native), 2)
                    self.assertTrue((output / 'allure-results/fone-run.json').is_file())
                elif mode == 'filtered':
                    self.assertEqual(calls, ['tools', 'collect'])
                    self.assertFalse(run.complete(summary['phases']))
                elif mode == 'insufficient-budget':
                    self.assertIn('baseline', calls)
                    self.assertNotIn('cpu', calls)
                    self.assertIn('memory', calls)
                    self.assertIn('reboot', calls)
                    cpu = next(row for row in summary['phases'] if row['name'] == 'cpu-stress')
                    self.assertEqual(cpu['status'], 'failed')
                elif mode in ('mcu-power-failed', 'led-failed', 'cpu-failed', 'one-skipped'):
                    self.assertIn('memory', calls)
                    self.assertEqual(calls.count('selftests'), 4)
                    self.assertIn('reboot', calls)
                    self.assertLessEqual(sum(row['status'] == 'skipped' for row in checks), 1)
                elif mode in ('uptime-failed', 'provider-teardown-failed'):
                    self.assertIn('mcu-uptime', calls)
                    self.assertIn('reboot', calls)
                elif mode in ('baseline-failed', 'tools-failed'):
                    self.assertNotIn('cpu', calls)
                    self.assertNotIn('selftests', calls)
                    self.assertIn('wifi-connect', calls)
                    self.assertIn('after-reboot-devices', calls)
                    self.assertEqual(calls.count('mcu-power info'), 3)
                elif mode == 'tools-build-failed':
                    # A failed workflow status is not proof that a valid bundle
                    # is absent. Real installation validates staged checksums.
                    self.assertIn('cpu', calls)
                    self.assertIn('selftests', calls)
                elif mode == 'reboot-failed':
                    self.assertNotIn('storage-after-reboot', calls)
                    self.assertTrue(any('test_ufs_file_persists_after_reboot' in row['nodeid']
                                        and row['status'] == 'failed' for row in checks))
                    self.assertIn('after-reboot-devices', calls)
                    self.assertIn('mcu-unit_tests', calls)
                    self.assertEqual(calls.count('reboot'), 2)
                    self.assertIn('usb-after-reboot', calls)
                    usb = next(row for row in native if row['fullName'].endswith('#test_dut_usb_returns_after_reboot'))
                    self.assertEqual(usb['status'], 'passed')
                elif mode == 'filtered-case':
                    self.assertEqual(len(checks), 261)
                    self.assertIn('cpu', calls)
                    self.assertIn('reboot', calls)
                    self.assertFalse(any(row['status'] == 'skipped' for row in checks))
                elif mode == 'wifi-setup-failed':
                    self.assertEqual(calls.count('wifi-acquire'), 10)
                    self.assertEqual(calls.count('selftests'), 4)
                elif mode == 'load-monitor-failed':
                    self.assertNotIn('memory', calls)
                    self.assertNotIn('selftests', calls)
                    self.assertIn('admit-memory', calls)
                    self.assertIn('admit-selftests', calls)
                    self.assertIn('wifi-connect', calls)
                    self.assertIn('final-check', calls)
                    self.assertIn('reboot', calls)
                elif mode == 'ssh-lost-after-reboot':
                    self.assertIn('state-linux', calls)
                    self.assertIn('after-reboot-devices', calls)
                    self.assertEqual(calls.count('mcu-power info'), 3)
                    self.assertIn('usb-after-reboot', calls)
                elif mode == 'last-teardown-failed':
                    self.assertEqual(checks[-1]['status'], 'failed')
                    phase = next(row for row in summary['phases'] if row['name'] == 'user-update')
                    self.assertEqual(phase['status'], 'failed')
                elif mode == 'expired-after-cpu':
                    self.assertNotIn('memory', calls)
                    self.assertNotIn('reboot', calls)
                    self.assertTrue(any('run' in row.get('blocked_by', {}) for row in checks))
                elif mode in ('standalone-prepare-failed', 'standalone-wrong-state'):
                    self.assertGreater(calls.count('state-mcu-standalone'), 1)
                    self.assertIn('state-linux', calls)
                    self.assertIn('cpu', calls)
                elif mode in ('standalone-desktop-failed', 'standalone-power-failed'):
                    self.assertIn('state-linux', calls)
                    self.assertIn('cpu', calls)
                    self.assertFalse(any(row['status'] == 'skipped' for row in checks))
                    failed = [row for row in checks if row['status'] == 'failed']
                    self.assertEqual(len(failed), 1)
                    self.assertTrue(all(row['checkpoint'] == 'mcu-standalone' for row in failed))
                elif mode == 'known-hardware-failures':
                    # Reported product defects complete their checks as expected failures.
                    known = [row for row in checks if row['status'] == 'xfailed']
                    self.assertEqual(len(known), 4)
                    self.assertEqual(sum('test_mcu_function_initialized' in row['nodeid'] for row in known), 3)
                    self.assertEqual(sum('test_main_bus_devices' in row['nodeid'] for row in known), 1)
                    self.assertFalse(any(row['status'] in ('failed', 'skipped') for row in checks))
                elif mode == 'typec-fixed':
                    # A fixed product turns the stale mark into a failure.
                    failed = [row for row in checks if row['status'] == 'failed']
                    self.assertEqual(len(failed), 3)
                    self.assertTrue(all('test_mcu_function_initialized' in row['nodeid'] for row in failed))
                elif mode == 'bus-device-missing':
                    # Any other missing chip is not the reported defect.
                    failed = [row for row in checks if row['status'] == 'failed']
                    self.assertEqual(len(failed), 1)
                    self.assertIn('test_main_bus_devices', failed[0]['nodeid'])
                elif mode == 'linux-return-failed':
                    self.assertNotIn('cpu', calls)
                    self.assertNotIn('before-devices', calls)
                    self.assertGreater(calls.count('state-linux'), 1)
                    self.assertEqual(calls.count('mcu-power info'), 3)
                    self.assertNotIn('usb-after-reboot', calls)
                    self.assertTrue(any('runtime' in row.get('blocked_by', {}) for row in checks))

                elif mode in ('candidate-identity-failed', 'linux-identity-failed'):
                    self.assertIn('before-devices', calls)
                    self.assertIn('cpu', calls)
                    self.assertIn('wifi-connect', calls)
                    self.assertIn('reboot', calls)
                elif mode == 'planned-identity-failed':
                    own_start = calls.index('before-usb-reboot')
                    self.assertNotIn('reboot', calls[:own_start])
                    self.assertIn('reboot', calls[own_start:])
                    self.assertIn('usb-after-reboot', calls)
                    usb = next(row for row in native if row['fullName'].endswith('#test_dut_usb_returns_after_reboot'))
                    self.assertEqual(usb['status'], 'passed')
                elif mode == 'usb-reboot-unchanged':
                    self.assertEqual(calls.count('reboot'), 2)
                    self.assertNotIn('usb-after-reboot', calls)
                    usb = next(row for row in native if row['fullName'].endswith('#test_dut_usb_returns_after_reboot'))
                    self.assertEqual(usb['status'], 'failed')
                elif mode == 'hello-close-timeout':
                    test_name = 'test_app_manager_install_run_close_uninstall'
                    check = next(row for row in checks if test_name in row['nodeid'])
                    self.assertEqual(check['status'], 'xfailed')
                    result = next(row for row in native if row['fullName'].endswith('#' + test_name))
                    self.assertEqual(result['status'], 'skipped')
                    self.assertIn('flipperone-system-testing#41', result['statusDetails']['message'])
                    self.assertIn('https://github.com/flipperdevices/flipperone-system-testing/issues/41',
                                  [link['url'] for link in result['links']])
                elif mode in ('functional-application-failed', 'functional-profile-failed',
                              'functional-network-setup-failed', 'wrong-live-functional-identity'):
                    functional = [row for row in checks if row['phase'] == 'functional-features']
                    self.assertEqual(len(functional), 18)
                    self.assertEqual(sum(row['status'] == 'passed' for row in functional), 17)
                    failed = [row for row in functional if row['status'] == 'failed']
                    expected = {
                        'functional-application-failed': 'test_flipctl_ipc',
                        'functional-profile-failed': 'test_profile_create_snapshot_restore_delete',
                        'functional-network-setup-failed': 'test_usb_ncm_payload_exchange',
                        'wrong-live-functional-identity': 'test_flipctl_ipc',
                    }[mode]
                    self.assertEqual(len(failed), 1)
                    self.assertIn(expected, failed[0]['nodeid'])
                    # The actual remaining case bodies must still run, rather
                    # than replacing verdict-dependent skips with setup errors.
                    self.assertIn('functional-app-apps-lifecycle', calls)
                    self.assertIn('functional-app-mediabox', calls)
                    self.assertIn('functional-boot-TV-Media-Box', calls)
                    self.assertIn('functional-boot-Router', calls)
                    self.assertIn('functional-profile-linux-update', calls)
                    self.assertIn('functional-network-ap', calls)
                    self.assertEqual(calls.count('wifi-acquire'), 10)
                    self.assertEqual(calls.count('wifi-release'), 10)
                    self.assertEqual(calls.count('wifi-connect'), 10)
                    if mode == 'wrong-live-functional-identity':
                        self.assertNotIn('functional-app-ipc', calls)
                        self.assertIn('functional-mcu-test_flipctl_remote_frame', calls)
                    if mode == 'functional-network-setup-failed':
                        self.assertNotIn('functional-network-usb', calls)
                    self.assertTrue(all(row['status'] == 'passed' for row in summary['phases']
                                        if row['name'] in set(run.REQUIRED_PHASES) - {'functional-features'}))
                    phase = next(row for row in summary['phases'] if row['name'] == 'functional-features')
                    self.assertEqual(phase['status'], 'failed')
                if mode != 'one-skipped':
                    self.assertFalse(any(row['status'] == 'skipped' for row in checks))

    def test_split_profiles_cover_every_combined_checkpoint_and_gate_completion(self):
        cases = {}
        runs = (
            ('qualification', 'passed', 262),
            ('qualification-linux', 'passed', 240),
            ('qualification-linux', 'ufs-failed', 240),
            ('qualification-linux', 'removable-failed', 240),
            ('qualification-mcu', 'passed', 26),
            ('qualification-mcu', 'filtered', 26),
        )
        for profile, mode, count in runs:
            with self.subTest(profile=profile, mode=mode), tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'results'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, mode, str(output), profile],
                                      cwd=ROOT, capture_output=True, text=True, timeout=45)
                passed = mode == 'passed'
                self.assertEqual(proc.returncode, 0 if passed else 1, (proc.stdout + proc.stderr)[-7000:])
                summary = run.read_json(output / 'summary.json')
                self.assertEqual(summary['status'], 'passed' if passed else 'failed')
                native = run.read_json(output / 'native-checks.json')
                self.assertEqual(native['expected_cases'], count)
                if mode in ('ufs-failed', 'removable-failed'):
                    phases = {row['name']: row['status'] for row in summary['phases']}
                    self.assertEqual(phases['ufs-file-integrity'], 'failed' if mode == 'ufs-failed' else 'passed')
                    self.assertEqual(phases['removable-file-integrity'],
                                     'passed' if mode == 'ufs-failed' else 'failed')
                    storage = {row['nodeid'].split('::')[-1].split('[')[0]: row['status']
                               for row in native['checks'] if '/storage/test_integrity.py::' in row['nodeid']}
                    self.assertEqual(storage, {
                        'test_ufs_file_write_and_crc32c_read': 'failed' if mode == 'ufs-failed' else 'passed',
                        'test_ufs_file_persists_after_reboot': 'failed' if mode == 'ufs-failed' else 'passed',
                        'test_removable_file_write_and_crc32c_read': 'passed' if mode == 'ufs-failed' else 'failed',
                    })
                if passed:
                    self.assertEqual(len(native['checks']), count)
                    cases[profile] = {row['nodeid'] for row in native['checks']}
                    calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
                    if profile == 'qualification-linux':
                        self.assertLess(calls.index('storage'), calls.index('storage-removable'))
                        self.assertLess(calls.index('storage-removable'), calls.index('reboot'))
                    if profile == 'qualification-mcu':
                        calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
                        self.assertEqual(calls[:5], ['state-linux', 'upload-mcu', 'upload', 'prepare', 'state-mcu-standalone'])
                self.assertEqual((output / 'fake-measurements-called').exists(), profile != 'qualification-mcu')
        self.assertEqual(cases['qualification'], cases['qualification-linux'] | cases['qualification-mcu'])

    def test_units_gate_requires_preparation_but_allows_an_independent_product_failure(self):
        for mode in ('passed', 'mcu-power-failed', 'install-failed'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'system'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, mode, str(output),
                                       'qualification-mcu-system'], cwd=ROOT,
                                      capture_output=True, text=True, timeout=45)
                self.assertEqual(proc.returncode, 0 if mode == 'passed' else 1, proc.stdout + proc.stderr)
                exported = Path(directory) / 'github-output'
                environment = {**os.environ, 'FO_LEASE': str(output / 'lease.json'),
                               'GITHUB_OUTPUT': str(exported)}
                gate = subprocess.run([sys.executable, 'tools/check_mcu_preparation.py',
                    '--candidate-dir', str(output / 'candidate'), '--prepared-dir', str(output)],
                    cwd=ROOT, env=environment, capture_output=True, text=True, timeout=10)
                if mode == 'install-failed':
                    self.assertEqual(gate.returncode, 1)
                    self.assertFalse(exported.exists())
                    self.assertIn('units blocked', gate.stderr)
                else:
                    self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)
                    self.assertEqual(exported.read_text(), 'ready=true\n')

    def test_failed_mcu_preparation_stops_before_any_hardware_checks(self):
        for profile in ('qualification-mcu', 'qualification-mcu-system'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'system'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'install-failed', str(output), profile],
                                      cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                checks = run.read_json(output / 'native-checks.json')['checks']
                self.assertEqual(len(checks), 1)
                self.assertEqual(checks[0]['status'], 'failed')
                calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
                self.assertIn('prepare', calls)
                self.assertEqual(calls[-1], 'collect')
                self.assertNotIn('state-mcu-standalone', calls)
                self.assertNotIn('mcu-unit_tests', calls)
                self.assertFalse((output / 'lease-summary.json').exists())
                self.assertIn('Candidate preparation failed', proc.stdout)

    def test_system_and_units_steps_share_one_preparation_and_cover_the_full_mcu_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            system = root / 'system'
            proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(system),
                                   'qualification-mcu-system'], cwd=ROOT, capture_output=True, text=True, timeout=45)
            self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr)[-6000:])
            system_checks = run.read_json(system / 'native-checks.json')['checks']
            calls = [json.loads(row) for row in (system / 'fake-calls.jsonl').read_text().splitlines()]
            self.assertEqual(calls.count('prepare'), 1)
            self.assertEqual(calls.count('mcu-unit_tests'), 1)  # Standalone embedded coverage.
            for mode in ('passed', 'mcu-failed', 'other-lease', 'linux-identity-failed', 'candidate-identity-failed'):
                with self.subTest(mode=mode):
                    units = root / ('units-' + mode)
                    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, mode, str(units),
                                           'qualification-mcu-units', str(system)], cwd=ROOT,
                                          capture_output=True, text=True, timeout=45)
                    self.assertEqual(proc.returncode, 0 if mode == 'passed' else 1, (proc.stdout + proc.stderr)[-6000:])
                    self.assertEqual(run.read_json(units / 'summary.json')['status'],
                                     'passed' if mode == 'passed' else 'failed')
                    calls_path = units / 'fake-calls.jsonl'
                    calls = [json.loads(row) for row in calls_path.read_text().splitlines()]
                    self.assertNotIn('prepare', calls)
                    self.assertNotIn('upload-mcu', calls)
                    self.assertFalse(any(row.startswith('state-') for row in calls))
                    if mode in ('passed', 'mcu-failed'):
                        self.assertEqual(calls.count('mcu-unit_tests'), 1)
                    else:
                        self.assertNotIn('mcu-unit_tests', calls)
                    if mode == 'passed':
                        checks = run.read_json(units / 'native-checks.json')['checks']
                        self.assertEqual(len(system_checks) + len(checks), 26)
                        from tests.profiles.qualification import MCU_QUALIFICATION, MCU_SYSTEM, MCU_UNITS
                        self.assertEqual(set(MCU_QUALIFICATION), set(MCU_SYSTEM) | set(MCU_UNITS))
                        self.assertFalse(set(MCU_SYSTEM) & set(MCU_UNITS))

    def test_units_stage_can_prepare_its_own_future_runner_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory).resolve() / 'units'
            proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(output),
                                   'qualification-mcu-units'], cwd=ROOT, capture_output=True, text=True, timeout=45)
            self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr)[-6000:])
            calls = [json.loads(row) for row in (output / 'fake-calls.jsonl').read_text().splitlines()]
            self.assertEqual(calls.count('prepare'), 1)
            self.assertEqual(calls.count('mcu-unit_tests'), 1)
            self.assertEqual(run.read_json(output / 'summary.json')['status'], 'passed')

    def test_mcu_history_ids_are_stable_across_python_processes(self):
        histories = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory).resolve() / 'results'
                proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'passed', str(output)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=45)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                records = [run.read_json(p) for p in (output/'allure-results').glob('*-result.json')]
                histories.append({(r['fullName'], r['name'], next(p['value'] for p in r['parameters'] if p['name'] == 'checkpoint')): r['historyId'] for r in records
                                  if r['fullName'].endswith('#test_mcu_runtime')})
                self.assertEqual(len(histories[-1]), 6)
        self.assertEqual(histories[0], histories[1])


@pytest.mark.parametrize('selection', ['functional', 'nonfunctional'])
def test_type_filter_cannot_pass_incomplete_qualification(tmp_path, selection):
    output = tmp_path / 'results'
    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'type-' + selection,
                           str(output), 'qualification-mcu'], cwd=ROOT,
                          capture_output=True, text=True, timeout=45)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert run.read_json(output / 'summary.json')['status'] == 'failed'
    native = run.read_json(output / 'native-checks.json')
    assert len(native['checks']) < native['expected_cases']


@pytest.mark.parametrize('fault,case', [
    ('hdmi-failed', 'test_mediabox_hdmi_smoke'),
    ('profile-boot-failed', 'test_create_change_rollback_return'),
    ('user-update-failed', 'test_release_update_boot_and_persistence'),
])
def test_new_full_catalog_failures_do_not_hide_other_cases(tmp_path, fault, case):
    output = tmp_path / 'results'
    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, fault, str(output), 'qualification-linux'],
                          cwd=ROOT, capture_output=True, text=True, timeout=45)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert run.read_json(output / 'summary.json')['status'] == 'failed'
    checks = run.read_json(output / 'native-checks.json')['checks']
    assert len(checks) == 240
    assert any(case in row['nodeid'] and row['status'] == 'failed' for row in checks)
    expected = {'test_mediabox_hdmi_smoke', 'test_create_change_rollback_return',
                'test_release_update_boot_and_persistence', 'test_invalid_package_rejection_and_recovery',
                'test_removable_file_write_and_crc32c_read'}
    assert all(any(name in row['nodeid'] for row in checks) for name in expected)


def test_absent_sd_is_reported_as_a_skip_without_hiding_any_other_case(tmp_path):
    output = tmp_path / 'results'
    proc = subprocess.run([sys.executable, '-c', FAKE_CONTROLLER, 'missing-sd', str(output), 'qualification-linux'],
                          cwd=ROOT, capture_output=True, text=True, timeout=45)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = run.read_json(output / 'summary.json')
    assert summary['status'] == 'passed'
    checks = run.read_json(output / 'native-checks.json')['checks']
    assert len(checks) == 240
    skipped = [row for row in checks if row['status'] == 'skipped']
    assert len(skipped) == 1
    assert skipped[0]['unavailable_resource'] == 'SD card'
    assert 'SD card is absent' in skipped[0]['skip_reason']
    phase = next(row for row in summary['phases'] if row['name'] == 'removable-file-integrity')
    assert phase['skipped_checks'] == [{'nodeid': skipped[0]['nodeid'], 'reason': skipped[0]['skip_reason']}]
    assert not any(row['status'] == 'failed' for row in checks)
    allure = [json.loads(path.read_text()) for path in (output / 'allure-results').glob('*-result.json')]
    result = next(row for row in allure if 'test_removable_file_write_and_crc32c_read' in row['fullName'])
    assert result['status'] == 'skipped'
    assert 'SD card is absent' in result['statusDetails']['message']
