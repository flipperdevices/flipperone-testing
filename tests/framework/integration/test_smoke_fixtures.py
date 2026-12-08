"""Exercise real smoke fixtures and assertions with synthetic command responses."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
SMOKE = r'''
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
import pytest
import fone_testing.infrastructure.builds.mcu as mcu
import fone_testing.pytest_plugin.fixtures.runtime as fixtures
from fone_testing.runtime.prepared import PreparedDut
from fone_testing.runtime.errors import ConnectionLost
from tests.framework.fakes.device import inventory
from tests.framework.fakes.mcu import REPLIES

mode, output = sys.argv[1], Path(sys.argv[2])
output.mkdir()
os.environ['FO_LEASE'] = str(output / 'lease.json')
component = 'linux' if mode in ('linux', 'missing-linux', 'wrong-board', 'prepare-fail', 'linux-dirty-mcu', 'linux-missing-mcu', 'linux-missing-identity', 'transient-prepare-fail', 'ssh-reacquire') else 'mcu'
state = 'mcu-standalone' if mode in ('mcu-standalone', 'bad-desktop') else component
os.environ['FONE_REPORT_SUITE'] = component + '-smoke-' + state
versions = {'linux': {'BUILD_ID': 'fake-linux', 'kernel': 'fake-kernel', 'profile': 'Desktop'},
 'mcu': {'rp2350_firmware_commit': 'abcdef12', 'rp2350_firmware_commit_dirty': 'false',
         'rp2350_firmware_target': '2', 'rp2350_hardware_uid': '1234567890abcdef'}}
if mode in ('linux-dirty-mcu', 'mcu-dirty'): versions['mcu']['rp2350_firmware_commit_dirty'] = 'true'
if mode == 'linux-missing-mcu': versions.pop('mcu')
if mode == 'linux-missing-identity': versions['linux'].pop('BUILD_ID')
lease = {'duts': [{'name': 'dut0', 'network': {'address': '192.0.2.10',
                    'username': 'user', 'password': 'synthetic-smoke-password'}}]}
Path(os.environ['FO_LEASE']).write_text(json.dumps(lease))

class FakePrepared(PreparedDut):
    def __init__(self, args):
        super().__init__(args)
        self.resources.commands.run = self.command
        self.resources.shell.run = self.ssh
        self.prepare_attempts = 0
    def command(self, argv, label, **kwargs):
        with (output / 'calls.txt').open('a') as trace: trace.write(json.dumps(argv) + '\n')
        assert argv[:2] in (['fo','state'], ['fo','uart']), 'No upload, flash or host command is permitted'
        if argv[1] == 'state':
            assert argv[3] == state
            self.prepare_attempts += 1
            if mode == 'ssh-reacquire' and self.prepare_attempts > 1:
                lease['duts'][0]['network']['address'] = '192.0.2.11'
                Path(os.environ['FO_LEASE']).write_text(json.dumps(lease))
            ready = {'ok': mode != 'prepare-fail' and not (mode == 'transient-prepare-fail' and self.prepare_attempts == 1), 'report': {'ok': True, 'state': state, 'versions': versions},
                     'lease': lease}
            Path(argv[argv.index('--report')+1]).write_text(json.dumps(ready))
            return SimpleNamespace(returncode=0, stdout=json.dumps(ready).encode())
        command = argv[4]
        if mode == 'mcu-uptime-failed' and command == 'uptime': raise AssertionError('Synthetic unavailable uptime')
        replies = {'device_info': ''.join(f'{k} : {v}\n' for k,v in versions.get('mcu', {}).items()),
            'free': 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n',
            'power info': 'state : charged\nBAT.level : 95%\nBAT.voltage : 8100 mV\nBAT.NTC : 30C\nUSB.voltage : 5000 mV\ncharger.temperature : 35C\ncharger.enabled : 1\n',
            'desktop get_run_app': ('no app is running\n' if state == 'mcu-standalone' and mode != 'bad-desktop'
                                    else 'running app: cpu_app_start\n'),
            'uptime': 'Uptime: 0h0m10s\n',
            'unit_tests': 'test_test_basic()\ncb_basic()\nnvm_basic()\nclay_basic()\nConsumed: 1 ms\nStatus: PASSED\n',
            **REPLIES}
        if mode == 'missing-mcu-log' and command == 'dmesg': replies[command] = 'log unavailable\n'
        return SimpleNamespace(returncode=0, stdout=replies[command].encode())
    def ssh(self, command, label, **kwargs):
        if mode == 'ssh-reacquire':
            with (output / 'ssh-addresses.txt').open('a') as trace:
                trace.write(label + ' ' + self.resources.network['address'] + '\n')
            if label == 'default' and self.prepare_attempts == 1:
                raise ConnectionLost('Synthetic temporary SSH exit 255')
            assert self.resources.network['address'] == lease['duts'][0]['network']['address']
        if label.endswith('-inventory'):
            with (output / 'inventories.txt').open('a') as trace: trace.write(label + '\n')
            value = {'devices': inventory(), 'diagnostics': {}}
            if mode == 'missing-linux': value['devices']['ufs'] = []
            if mode == 'wrong-board': value['devices']['model'] = 'Flipper One rev. other'
        elif label.endswith('-udev'): return SimpleNamespace(stdout=b'')
        else: value = {'BUILD_ID': 'fake-linux', **versions['linux'], 'arch': 'aarch64', 'boot_id': 'synthetic-boot'}
        return SimpleNamespace(stdout=json.dumps(value).encode())

fixtures.PreparedDut = FakePrepared
raise SystemExit(pytest.main((['tests/product', '-m', 'linux_smoke'] if component == 'linux' else ['tests/product/system/test_mcu_runtime.py']) + ['-q', '-p','no:cacheprovider',
    '--system-output', str(output), '--mcu-state', 'mcu-standalone' if state == 'mcu-standalone' else 'mcu',
    '--alluredir', str(output/'allure-results'), '--allure-no-capture']))
'''


@pytest.mark.parametrize('mode,count,status', [('linux',60,'passed'), ('mcu',8,'passed'),
    ('mcu-standalone',8,'passed'), ('bad-desktop',8,'failed'), ('missing-mcu-log',8,'passed'),
    ('missing-linux',60,'failed'), ('wrong-board',60,'failed'), ('prepare-fail',60,'broken'),
    ('linux-dirty-mcu',60,'passed'), ('linux-missing-mcu',60,'passed'),
    ('linux-missing-identity',60,'failed'), ('mcu-dirty',8,'failed'), ('mcu-uptime-failed',8,'failed'), ('transient-prepare-fail',60,'broken'), ('ssh-reacquire',60,'broken')])
def test_independent_smoke_uses_shared_fixtures_and_native_allure(tmp_path, mode, count, status):
    output = tmp_path / mode
    proc = subprocess.run([sys.executable, '-c', SMOKE, mode, str(output)], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == (0 if status == 'passed' else 1), proc.stdout + proc.stderr
    native = output / 'allure-results'
    records = [json.loads(path.read_text()) for path in native.glob('*-result.json')]
    assert len(records) == count
    assert any(row['status'] == status for row in records)
    # An expected failure of a reported product defect is the only other outcome of a clean run.
    known = [row for row in records if row['status'] == 'skipped']
    assert all('flipperone-project#' in row['statusDetails']['message'] for row in known)
    if status == 'passed':
        assert all(row['status'] == 'passed' for row in records if row not in known)
    if mode in ('linux', 'missing-linux', 'linux-dirty-mcu', 'linux-missing-mcu', 'linux-missing-identity'):
        assert len((output / 'inventories.txt').read_text().splitlines()) == 1
        assert sum('.Test' in row['fullName'] for row in records) == 59
    assert len(known) <= 1
    if status == 'passed':
        assert all(not row['name'].startswith('test_') for row in records)
        # A fixture's step belongs to setup: each case describes itself in its own body.
        assert all(row.get('steps') for row in records)
        for row in records:
            labels = {label['name']: label['value'] for label in row['labels']}
            assert labels['test_scope'] == 'product'
            assert labels['parentSuite'] == labels['test_type']
            assert labels['subSuite'] == labels['component']
            assert all(labels.get(field) for field in ('component', 'suite', 'test_level'))
    assert 'synthetic-smoke-password' not in (output / 'ready.json').read_text()
    assert all('synthetic-smoke-password' not in path.read_text() for path in native.iterdir())
    calls = [json.loads(line) for line in (output / 'calls.txt').read_text().splitlines()]
    attempts = sum(call[:2] == ['fo','state'] for call in calls)
    assert attempts == (count if mode == 'prepare-fail' else 2 if mode in ('transient-prepare-fail', 'ssh-reacquire') else 1)
    if mode == 'prepare-fail': assert len(calls) == count
    if mode == 'transient-prepare-fail':
        assert sum(row['status'] == 'broken' for row in records) == 1
        assert sum(row['status'] == 'passed' for row in records) == count - 1 - len(known)
    if mode == 'ssh-reacquire':
        assert sum(row['status'] == 'broken' for row in records) == 1
        assert sum(row['status'] == 'passed' for row in records) == count - 1 - len(known)
        addresses = (output / 'ssh-addresses.txt').read_text().splitlines()
        assert addresses[0].endswith(' 192.0.2.10')
        assert 'default 192.0.2.10' in addresses
        assert addresses[-1].endswith(' 192.0.2.11')
        assert len((output / 'inventories.txt').read_text().splitlines()) == 2

    if mode in ('mcu', 'mcu-standalone', 'bad-desktop', 'missing-mcu-log'):
        assert sum(call[4] == 'power info' for call in calls if call[1] == 'uart') == 1
        assert sum(call[4] == 'dmesg' for call in calls if call[1] == 'uart') == 1
    if mode in ('linux-missing-identity', 'mcu-dirty'):
        assert sum(row['status'] == 'failed' for row in records) == 1
        assert sum(row['status'] == 'passed' for row in records) == count - 1 - len(known)
    if mode == 'mcu-uptime-failed':
        assert sum(row['status'] == 'passed' for row in records) == count - 1 - len(known)
    if mode == 'missing-mcu-log':
        assert any('MCU log unavailable' in path.read_text() for path in native.glob('*-container.json'))
