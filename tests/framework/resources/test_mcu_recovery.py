"""Exercise the recovery boundary without a lease or a hardware operation."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from fone_testing.runtime.errors import Failure
from fone_testing.sdk import DeviceResources, Lab
from tests.e2e.mcu_recovery.session import McuRecovery

RECOVERY = 'tests/e2e/mcu_recovery'


@pytest.mark.parametrize('extra, message', [
    ([], '--mcu-state mcu-standalone'),
    (['--mcu-state', 'mcu-standalone'], '--mcu-recovery-manifest'),
    (['tests/mcu/test_runtime.py'], 'separately from other tests'),
])
def test_recovery_requires_explicit_isolated_execution(tmp_path, extra, message):
    result = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', RECOVERY, *extra],
        cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True, timeout=30,
        env={**os.environ, 'FO_LEASE': str(tmp_path / 'no-lease.json')},
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert message in result.stderr


@pytest.fixture
def manifest(tmp_path):
    value = dict(schema=1, hardware='flipper-one', target='f2', source_revision='a' * 40,
                 expect=dict(rp2350_firmware_target='2', rp2350_firmware_commit_dirty='false',
                             rp2350_firmware_commit='aaaaaaa', rp2350_firmware_version='test'),
                 linux=dict(BUILD_ID='123', kernel='test', profile='desktop', root_uuid='root'))
    for name in ('recovery', 'normal', 'updater', 'periphery'):
        payload = name.encode()
        (tmp_path / name).write_bytes(payload)
        value[name] = dict(path=name, sha256=hashlib.sha256(payload).hexdigest())
    path = tmp_path / 'inputs.json'
    path.write_text(json.dumps(value))
    return path


def test_bad_input_prevents_snapshot_or_write(manifest, tmp_path):
    (tmp_path / 'normal').write_bytes(b'changed')
    resources = DeviceResources(output=tmp_path, timeout_seconds=30)
    resources.commands = Mock()
    with pytest.raises(Failure, match='SHA-256 differs: normal'):
        McuRecovery(resources, Lab(resources), manifest)
    resources.commands.run.assert_not_called()


@pytest.mark.parametrize('bad_restore, failed_body', [(False, False), (True, False), (True, True)])
def test_recovery_restores_after_deadline_and_preserves_body_failure(manifest, tmp_path, bad_restore, failed_body):
    resources = DeviceResources(output=tmp_path, timeout_seconds=30)
    calls = []

    def run(argv, label, timeout, purpose):
        action = argv[3]
        calls.append((action, purpose))
        report = dict(operation='mcu-recovery', action=action, ok=True, flash_sha256='a' * 64,
                      identity={'uid': 'original'}, boot={'slot': 'A', 'identity': {'uid': 'original'}})
        if action == 'restore':
            report.update(verified=True, flash_sha256='b' * 64 if bad_restore else 'a' * 64)
        Path(argv[-1]).write_text(json.dumps(dict(ok=True, report=report, password='sensitive-value')))

    resources.commands.run = run
    recovery = McuRecovery(resources, Lab(resources), manifest)

    def exercise():
        with recovery.cycle():
            resources.network = {'address': '192.0.2.1'}
            resources.deadline = 0
            if failed_body:
                raise AssertionError('original failure')

    if failed_body:
        with pytest.raises(AssertionError, match='original failure'):
            exercise()
    elif bad_restore:
        with pytest.raises(Failure, match='original snapshot'):
            exercise()
    else:
        exercise()
    assert calls == [('begin', 'operation'), ('restore', 'cleanup')]
    assert resources.network is None
    assert bool(resources.quarantined) == bad_restore
    assert 'sensitive-value' not in (tmp_path / 'mcu-recovery-restore.json').read_text()


def test_wrong_linux_root_blocks_updater_upload(manifest, tmp_path):
    resources = DeviceResources(output=tmp_path, timeout_seconds=30)
    resources.shell = Mock()
    resources.shell.run.return_value.stdout = b'other-root\n'
    linux = Mock()
    linux.identity.return_value.as_dict.return_value = dict(BUILD_ID='123', kernel='test', profile='desktop')
    recovery = McuRecovery(resources, Mock(), manifest)
    with pytest.raises(Failure, match='root_uuid'):
        with recovery.i2c_inputs(linux):
            pytest.fail('Unexpected I2C access')
    resources.shell.upload.assert_not_called()


def test_interruption_uses_the_block_index_of_the_current_attempt(monkeypatch, tmp_path):
    from tests.e2e.mcu_recovery import sender

    writes = []

    class Device:
        def write_block(self, address, data):
            writes.append(int.from_bytes(data[-4:-2], 'little'))

    def update():
        device = Device()
        for count in (100, 160):  # A retry starts at index zero.
            for index in range(count):
                device.write_block(0xf040, bytes(256) + index.to_bytes(2, 'little') + bytes(2))

    stop = Mock(side_effect=SystemExit(86))
    monkeypatch.setattr(sender, 'os', Mock(_exit=stop))
    sender.send({'McuI2C': Device, 'Reg': Mock(FW_DATA=0xf040), 'main': update}, tmp_path, interrupt=True)
    stop.assert_called_once_with(86)
    assert writes == [*range(100), *range(128)]


@pytest.mark.parametrize('attachment_error', [None, ValueError('attachment rejected')])
def test_failed_operation_attaches_scrubbed_report_and_keeps_command_error(tmp_path, attachment_error):
    lab = Lab(DeviceResources(output=tmp_path, timeout_seconds=30))
    lab.attach = Mock(side_effect=attachment_error)

    def run(argv, *args, **kwargs):
        Path(argv[-1]).write_text(json.dumps({'ok': False, 'error': 'bad flash', 'password': 'hidden'}))
        raise Failure('fo exited with status 1')

    lab.resources.commands.run = run
    with pytest.raises(Failure, match='fo exited with status 1'):
        lab.mcu_recovery('begin')
    lab.attach.assert_called_once_with(
        'MCU recovery begin', {'ok': False, 'error': 'bad flash', 'password': '[redacted]'})
