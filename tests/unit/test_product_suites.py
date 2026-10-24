"""Exercise real smoke fixtures and assertions with synthetic command responses."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from nightly.run import Failure
from reporting.sanitize import Sanitizer
from system_tests.prepared import PreparedDut

ROOT = Path(__file__).resolve().parents[2]
SMOKE = r'''
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from nightly import mcu
import system_tests.fixtures as fixtures
from system_tests.prepared import PreparedDut
sys.path.insert(0, str(Path.cwd() / 'tests/unit'))
from fake_device import inventory

mode, output = sys.argv[1], Path(sys.argv[2])
output.mkdir()
os.environ['FO_LEASE'] = str(output / 'lease.json')
component = 'linux' if mode in ('linux', 'missing-linux', 'prepare-fail') else 'mcu'
state = 'mcu-standalone' if mode in ('mcu-standalone', 'bad-desktop') else component
os.environ['FO_REPORT_SUITE'] = component + '-smoke-' + state
versions = {'linux': {'BUILD_ID': 'fake-linux', 'kernel': 'fake-kernel', 'profile': 'Desktop'},
 'mcu': {'rp2350_firmware_commit': 'abcdef12', 'rp2350_firmware_commit_dirty': 'false',
         'rp2350_firmware_target': '2', 'rp2350_hardware_uid': '1234567890abcdef'}}
lease = {'duts': [{'name': 'dut0', 'network': {'address': '192.0.2.10',
                    'username': 'user', 'password': 'synthetic-smoke-password'}}]}
Path(os.environ['FO_LEASE']).write_text(json.dumps(lease))

class FakePrepared(PreparedDut):
    def __init__(self, args):
        super().__init__(args)
        self.commands.run = self.command
        self.dut._shell.run = self.ssh
    def command(self, argv, label, **kwargs):
        with (output / 'calls.txt').open('a') as trace: trace.write(json.dumps(argv) + '\n')
        assert argv[:2] in (['fo','state'], ['fo','uart']), 'No upload, flash or host command is permitted'
        if argv[1] == 'state':
            assert argv[3] == state
            ready = {'ok': mode != 'prepare-fail', 'report': {'ok': True, 'state': state, 'versions': versions},
                     'lease': lease}
            Path(argv[argv.index('--report')+1]).write_text(json.dumps(ready))
            return SimpleNamespace(returncode=0, stdout=json.dumps(ready).encode())
        command = argv[4]
        replies = {'device_info': ''.join(f'{k} : {v}\n' for k,v in versions['mcu'].items()),
            'free': 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n',
            'power info': 'state : charged\nBAT.level : 95%\nBAT.voltage : 8100 mV\nBAT.NTC : 30C\nUSB.voltage : 5000 mV\ncharger.temperature : 35C\ncharger.enabled : 1\n',
            'desktop get_run_app': ('no app is running\n' if state == 'mcu-standalone' and mode != 'bad-desktop'
                                    else 'running app: cpu_app_start\n'),
            'uptime': 'Uptime: 0h0m10s\n',
            'unit_tests': 'test_test_basic()\ncb_basic()\nnvm_basic()\nclay_basic()\nConsumed: 1 ms\nStatus: PASSED\n'}
        return SimpleNamespace(returncode=0, stdout=replies[command].encode())
    def ssh(self, command, label, **kwargs):
        if label.endswith('-inventory'):
            with (output / 'inventories.txt').open('a') as trace: trace.write(label + '\n')
            value = {'devices': inventory(), 'diagnostics': {}}
            if mode == 'missing-linux': value['devices']['ufs'] = []
        elif label.endswith('-udev'): return SimpleNamespace(stdout=b'')
        else: value = {**versions['linux'], 'arch': 'aarch64', 'boot_id': 'synthetic-boot'}
        return SimpleNamespace(stdout=json.dumps(value).encode())

fixtures.PreparedDut = FakePrepared
raise SystemExit(pytest.main(['tests/' + component, '-q', '-p','no:cacheprovider',
    '--system-output', str(output), '--mcu-state', 'mcu-standalone' if state == 'mcu-standalone' else 'mcu',
    '--alluredir', str(output/'allure-results'), '--allure-no-capture']))
'''


@pytest.mark.parametrize('mode,count,status', [('linux',22,'passed'), ('mcu',6,'passed'),
    ('mcu-standalone',6,'passed'), ('bad-desktop',6,'failed'),
    ('missing-linux',22,'failed'), ('prepare-fail',22,'broken')])
def test_independent_smoke_uses_shared_fixtures_and_native_allure(tmp_path, mode, count, status):
    output = tmp_path / mode
    proc = subprocess.run([sys.executable, '-c', SMOKE, mode, str(output)], cwd=ROOT,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == (0 if status == 'passed' else 1), proc.stdout + proc.stderr
    native = output / 'allure-results'
    records = [json.loads(path.read_text()) for path in native.glob('*-result.json')]
    assert len(records) == count
    assert any(row['status'] == status for row in records)
    if status == 'passed':
        assert all(row['status'] == 'passed' for row in records)
    if mode in ('linux', 'missing-linux'):
        assert len((output / 'inventories.txt').read_text().splitlines()) == 1
        assert sum(row['fullName'].startswith('tests.preparation.test_linux_devices#') for row in records) == 21
    assert not any(row['status'] == 'skipped' for row in records)
    if status == 'passed':
        assert all(row.get('steps') for row in records)
    assert 'synthetic-smoke-password' not in (output / 'ready.json').read_text()
    assert all('synthetic-smoke-password' not in path.read_text() for path in native.iterdir())
    calls = [json.loads(line) for line in (output / 'calls.txt').read_text().splitlines()]
    assert sum(call[:2] == ['fo','state'] for call in calls) == 1
    if mode == 'prepare-fail': assert len(calls) == 1


def test_preparation_failure_discards_partial_ready_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    lease = tmp_path / 'lease.json'; lease.write_text('{"duts":[]}')
    monkeypatch.setenv('FO_LEASE', str(lease))
    dut = PreparedDut(SimpleNamespace(output=tmp_path/'results', started_at=None, timeout_seconds=30))
    from reporting.pytest_plugin import Reporting
    dut.reporting = Reporting(Sanitizer(), enabled=False)
    def fail(*a, **k):
        (dut.output / 'ready.json').write_text('{"password":"partial')
        raise Failure('preparation failed')
    monkeypatch.setattr(dut.commands, 'run', fail)
    with pytest.raises(Failure, match='preparation failed'):
        dut.prepare('linux', 'linux')
    assert not (dut.output / 'ready.json').exists()


@pytest.mark.parametrize('current,stable', [
    ('tests.integration.test_nightly.TestMcuBefore#test_mcu_runtime',
     'tests.nightly.test_linux.TestMcuBefore#test_mcu_runtime'),
    ('tests.linux.test_devices.TestLinuxDevices#test_ufs_initialized',
     'tests.preparation.test_linux_devices#test_ufs_initialized')])
def test_suite_move_preserves_existing_allure_history(current, stable):
    sanitizer = Sanitizer()
    old = sanitizer.clean_result({'fullName': stable, 'parameters': [{'name':'suite','value':'nightly-linux'}]})
    new = sanitizer.clean_result({'fullName': current, 'parameters': [{'name':'suite','value':'nightly-linux'}]})
    assert new['fullName'] == stable
    assert new['historyId'] == old['historyId']
