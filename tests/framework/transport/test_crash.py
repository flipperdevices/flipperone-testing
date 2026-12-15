"""A leased UART event must win over an SSH timeout or exit 255."""
import json
import os
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace

import pytest

from fone_testing.infrastructure.lab.crashes import CrashGuard
from fone_testing.runtime.context import RunContext


@pytest.fixture
def leased(tmp_path, monkeypatch):
    folder = tmp_path / 'logs' / 'fone01'
    folder.mkdir(parents=True)
    (folder / 'session.json').write_text(json.dumps(
        dict(id='session', phase='job', lease='lease', place='fone01')))
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps(dict(lease='lease', duts=[dict(name='dut0', place='fone01', kind='probe')])))
    monkeypatch.setenv('FO_LEASE', str(lease))
    monkeypatch.setenv('FO_LOG_DIR', str(folder.parent))
    ctx = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=600))
    ctx.resources.crash_guard = CrashGuard.managed()
    ctx.resources.network = dict(username='test', address='192.0.2.1')
    ctx.resources.env.update(PATH=str(tmp_path) + os.pathsep + os.environ['PATH'])
    return ctx, folder / 'crash_detected.flag'


def event(**fields):
    return dict(dict(session='session', lease='lease', phase='job', channel='mcu-log',
                     event_id='example', at='now', text='[CRASH] Main'), **fields)


def ssh(tmp_path, source):
    path = tmp_path / 'ssh'
    path.write_text(f'#!{sys.executable}\n' + source)
    path.chmod(0o700)


@pytest.mark.parametrize('mode', ['wait', 'transfer', 'exit255', 'sshpass'])
def test_fault_interrupts_only_live_operations(leased, tmp_path, mode):
    ctx, flag = leased
    if mode == 'sshpass':
        if not shutil.which('sshpass'):
            pytest.skip('Requires sshpass')
        ctx.resources.network['password'] = 'fake'
    pid = tmp_path / 'pid'
    ssh(tmp_path, f"""
import os,time
from pathlib import Path
Path({str(pid)!r}).write_text(str(os.getpid()))
print('partial output',flush=True)
Path({str(flag)!r}).write_text({json.dumps(event())!r})
if {mode!r} == 'exit255':
    raise SystemExit(255)
time.sleep(5)
""")
    start = time.monotonic()
    with pytest.raises(AssertionError, match='MCU crash'):
        if mode == 'transfer':
            ctx.resources.shell.download(['true'], tmp_path / 'out', 'hang', timeout=300)
        else:
            ctx.resources.shell.run(['true'], 'hang', timeout=300, check=False)
    assert time.monotonic() - start < 4
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    if mode != 'transfer':
        assert 'partial output' in (tmp_path / 'hang.log').read_text()
    ssh(tmp_path, 'print("ok")')
    for purpose in ('diagnostic', 'cleanup'):
        assert ctx.resources.shell.run(['true'], purpose, purpose=purpose).returncode == 0


def test_slow_stdin_across_wait_slice(leased, tmp_path):
    ctx, _ = leased
    ssh(tmp_path, 'import sys,time; time.sleep(1.2); print(len(sys.stdin.buffer.read()))')
    data = b'ab' * 1024**2
    proc = ctx.resources.shell.run(['true'], 'stdin', input=data, timeout=3)
    assert int(proc.stdout) == len(data)


def test_foreign_flag_is_not_a_product_crash(leased):
    from fone_testing.runtime.errors import Failure
    ctx, flag = leased
    flag.write_text(json.dumps(event(session='prior')))
    with pytest.raises(Failure, match='foreign'):
        ctx.resources.crash_guard.check()


@pytest.mark.parametrize('channel', ['cpu-console', 'probe-cli'])
def test_non_mcu_channel_cannot_trigger_ssh_abort(leased, channel):
    ctx, flag = leased
    flag.write_text(json.dumps(event(channel=channel)))
    ctx.resources.crash_guard.check()


def test_legacy_flag_without_id_aborts_before_launch_and_stays_latched(leased, tmp_path):
    ctx, flag = leased
    data = event()
    del data['event_id']
    flag.write_text(json.dumps(data))
    ssh(tmp_path, 'raise SystemExit(255)')
    for _ in range(2):
        with pytest.raises(AssertionError, match='MCU crash'):
            ctx.resources.shell.run(['true'], 'pre-existing')
        flag.write_text(json.dumps(event(channel='probe-cli')))


def test_wait_slice_does_not_replace_overall_timeout(leased, tmp_path):
    from fone_testing.runtime.errors import CommandTimeout
    ctx, _ = leased
    ssh(tmp_path, 'import time; print("partial", flush=True); time.sleep(10)')
    with pytest.raises(CommandTimeout, match='within 1.3 seconds'):
        ctx.resources.shell.run(['true'], 'slow', timeout=1.3)
    assert 'partial' in (tmp_path / 'slow.log').read_text()


def test_reboot_refreshes_linux_on_a_lease_without_dut_usb(leased, tmp_path, monkeypatch):
    ctx, flag = leased
    guard = ctx.resources.crash_guard
    guard.fault = event()
    ctx.resources.crash_guard = None
    lease = Path(os.environ['FO_LEASE'])
    def reboot(argv, label, timeout):
        updated = json.loads(lease.read_text())
        updated['duts'][0]['network'] = dict(username='test', address='192.0.2.2')
        lease.write_text(json.dumps(updated))
        Path(argv[-1]).write_text(json.dumps(dict(ok=True, report=dict(
            ok=True, state='linux', event_id='example'))))
    monkeypatch.setattr(ctx.resources.commands, 'run', reboot)
    calls = []
    monkeypatch.setattr(ctx.resources.shell, 'run', lambda *a, **k: calls.append(ctx.resources.network['address']))
    assert ctx.lab.reboot_after_crash(guard) == 'linux'
    assert calls == ['192.0.2.2']
