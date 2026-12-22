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
from fone_testing.runtime.errors import Failure, McuCrashed, cleanup_access

pytest_plugins = ('pytester',)
START = dict(event='session-start', phase='job')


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


def journal(*rows):
    return ''.join(json.dumps(row) + '\n' for row in rows)


def ssh(tmp_path, source):
    path = tmp_path / 'ssh'
    path.write_text(f'#!{sys.executable}\n' + source)
    path.chmod(0o700)


@pytest.mark.parametrize('mode', ['wait', 'transfer', 'exit255', 'sshpass', 'overwritten', 'rotated'])
def test_fault_interrupts_only_live_operations(leased, tmp_path, mode):
    ctx, flag = leased
    if mode == 'sshpass':
        if not shutil.which('sshpass'):
            pytest.skip('Requires sshpass')
        ctx.resources.network['password'] = 'fake'
    pid = tmp_path / 'pid'
    watchdog = event(channel='probe-cli', event_id='watchdog')
    ssh(tmp_path, f"""
import os,time
from pathlib import Path
Path({str(pid)!r}).write_text(str(os.getpid()))
print('partial output',flush=True)
flag = Path({str(flag)!r})
if {mode!r} in ('overwritten', 'rotated'):
    path = flag.with_name('events.jsonl')
    path.write_text({journal(START, event(event='fault'))!r})
    if {mode!r} == 'rotated':
        path.replace(flag.with_name('events.jsonl.1'))
    with path.open('a') as stream:
        stream.write({journal(dict(watchdog, event='fault'))!r})
    flag.write_text({json.dumps(watchdog)!r})
else:
    flag.write_text({json.dumps(event())!r})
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
    with cleanup_access(ctx.resources):
        assert ctx.resources.shell.run(['true'], 'finalizer').returncode == 0


@pytest.mark.parametrize('expected_crash', [False, True])
def test_smoke_without_console_check_catches_overwritten_crash(leased, pytester, monkeypatch, expected_crash):
    _, flag = leased
    panic = event(channel='cpu-console', event_id='panic')
    monkeypatch.setenv('PATH', str(pytester.path))  # No real fo commands.
    monkeypatch.delenv('FONE_WIFI_URL', raising=False)  # wifi_router would fail before suite.
    pytester.makeini(f'[pytest]\npythonpath = {Path(__file__).resolve().parents[3] / "src"}')
    pytester.makeconftest("""
        from fone_testing.runtime.prepared import PreparedDut
        pytest_plugins = ('fone_testing.pytest_plugin.reporting', 'fone_testing.pytest_plugin.fixtures')
        PreparedDut.prepare = lambda *args: None
    """)
    pytester.makepyfile(f"""
        from pathlib import Path
        import pytest
        from fone_testing.runtime.errors import McuCrashed

        @pytest.mark.fone_platform('mcu')
        @pytest.mark.xfail({expected_crash}, raises=McuCrashed, strict=True, reason='Known MCU crash')
        def test_smoke(suite):
            flag = Path({str(flag)!r})
            flag.with_name('events.jsonl.1').write_text({journal(START, event(event='fault'))!r})
            flag.with_name('events.jsonl').write_text({journal(dict(panic, event='fault'))!r})
            flag.write_text({json.dumps(panic)!r})

        @pytest.mark.fone_platform('mcu')
        def test_after_failed_recovery(wifi_router, suite):
            pytest.fail('A quarantined DUT must not run another case')
    """)
    result = pytester.runpytest_subprocess('-q', '-rs', '--alluredir=allure-results')
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    assert json.loads((pytester.path / 'allure-results/fone-run.json').read_text())['pytest_exit_code'] == 1
    if expected_crash:
        # Both call and teardown observe the same latched crash.
        result.assert_outcomes(xfailed=2, skipped=1)
    else:
        result.assert_outcomes(failed=1, skipped=1)
    result.stdout.fnmatch_lines(['*SKIPPED*DUT controller quarantined*recovery failed*'])
    result.stdout.fnmatch_lines(['*MCU crash on dut0 (example)*'])


def test_no_fault_needs_no_journal(leased, monkeypatch):
    ctx, _ = leased
    guard = ctx.resources.crash_guard
    monkeypatch.setattr(guard, '_journal_faults', lambda: pytest.fail('Unexpected journal read'))
    guard.check()


def test_fault_acknowledged_by_the_lab_during_the_case_is_not_a_crash(leased):
    ctx, flag = leased
    guard = ctx.resources.crash_guard  # created before the fault, as for every test case
    flag.write_text(json.dumps(event()))
    events = flag.with_name('events.jsonl')
    events.write_text(journal(START, event(event='fault'), dict(event='mcu-crash-recovered', event_id='example')))
    guard.check()
    with events.open('a') as stream:
        stream.write(journal(event(event='fault', event_id='new')))
    flag.write_text(json.dumps(event(event_id='new')))
    with pytest.raises(McuCrashed, match='new'):
        guard.check()


@pytest.mark.parametrize('prefix', [0, 12, len(journal(START)) + 12])
def test_rotation_preserves_unread_tail_across_multiple_segments(leased, prefix):
    ctx, flag = leased
    guard = ctx.resources.crash_guard
    flag.write_text(json.dumps(event(channel='probe-cli', event_id='watchdog')))
    active = flag.with_name('events.jsonl')
    data = journal(START, event(event='fault', event_id='new'))
    active.write_text(data[:prefix])
    if prefix:
        guard.check()
    with active.open('a') as stream:
        stream.write(data[prefix:])
    active.replace(flag.with_name('events.jsonl.2'))
    flag.with_name('events.jsonl.1').write_text(journal(dict(event='mcu-crash-captured', event_id='new')))
    active.write_text(journal(event(event='fault', channel='probe-cli', event_id='watchdog')))
    with pytest.raises(McuCrashed, match='new'):
        guard.check()


def test_ack_in_next_segment_suppresses_only_its_fault(leased):
    _, flag = leased
    session = flag.with_name('session.json')
    session.write_text(json.dumps(dict(json.loads(session.read_text()), recovered_mcu_event='second')))
    flag.write_text(json.dumps(event(channel='probe-cli', event_id='watchdog')))
    flag.with_name('events.jsonl.2').write_text(journal(START, event(event='fault', event_id='first')))
    flag.with_name('events.jsonl.1').write_text(journal(
        dict(event='mcu-crash-recovered', event_id='first'), event(event='fault', event_id='second')))
    flag.with_name('events.jsonl').write_text(journal(
        dict(event='mcu-crash-recovered', event_id='second'), event(event='fault', event_id='third'),
        event(event='fault', channel='probe-cli', event_id='watchdog')))
    with pytest.raises(McuCrashed, match='third'):
        CrashGuard.managed().check()


@pytest.mark.parametrize('limit', ['MAX_EVENT_BYTES', 'MAX_EVENT_LINE_BYTES', 'MAX_EVENTS', 'MAX_SEGMENTS'])
def test_journal_limits_apply_across_rotation(leased, monkeypatch, limit):
    ctx, flag = leased
    flag.write_text(json.dumps(event(channel='probe-cli')))
    flag.with_name('events.jsonl.1').write_text(journal(START))
    flag.with_name('events.jsonl').write_text(journal(dict(event='next')))
    monkeypatch.setattr('fone_testing.reporting.evidence.probe.' + limit,
                        len(journal(START)) if limit == 'MAX_EVENT_BYTES' else 1)
    with pytest.raises(Failure, match='journal'):
        ctx.resources.crash_guard.check()


@pytest.mark.parametrize('gap', ['pruned', 'missing', 'truncated', 'no-start', 'partial', 'no-active'])
def test_discontinuous_journal_is_an_infrastructure_failure(leased, gap):
    ctx, flag = leased
    guard = ctx.resources.crash_guard
    flag.write_text(json.dumps(event(channel='cpu-console')))
    active = flag.with_name('events.jsonl')
    active.write_text(journal(START))
    if gap in ('pruned', 'truncated'):
        guard.check()
    if gap == 'truncated':
        active.write_text('')
    else:
        archive = flag.with_name('events.jsonl.2' if gap == 'missing' else 'events.jsonl.1')
        active.replace(archive)
        if gap == 'pruned':
            archive.rename(flag.with_name('discarded'))
        if gap == 'no-start':
            archive.write_text(journal(dict(event='later')))
        if gap == 'partial':
            with archive.open('a') as stream:
                stream.write('{"event":')
        if gap != 'no-active':
            active.write_text(journal(dict(event='later')))
    with pytest.raises(Failure, match='journal'):
        guard.check()


def test_rotated_journal_cannot_supply_a_foreign_fault(leased):
    ctx, flag = leased
    flag.write_text(json.dumps(event(channel='probe-cli')))
    flag.with_name('events.jsonl.1').write_text(journal(START, event(event='fault', session='other')))
    flag.with_name('events.jsonl').write_text(journal(dict(event='later')))
    with pytest.raises(Failure, match='foreign'):
        ctx.resources.crash_guard.check()


def test_journal_ignores_each_acknowledged_incident_and_retries_partial_append(leased):
    _, flag = leased
    session = flag.with_name('session.json')
    session.write_text(json.dumps(dict(json.loads(session.read_text()), recovered_mcu_event='second')))
    flag.write_text(json.dumps(event(channel='probe-cli', event_id='watchdog')))
    journal = flag.with_name('events.jsonl')
    with journal.open('w') as stream:
        for key in ('first', 'second'):
            print(json.dumps(event(event='fault', event_id=key)), file=stream)
            print(json.dumps(dict(event='mcu-crash-recovered', event_id=key)), file=stream)
    guard = CrashGuard.managed()
    guard.check()
    line = json.dumps(event(event='fault', event_id='third'))
    with journal.open('a') as stream:
        stream.write(line[:12])
    guard.check()
    with journal.open('a') as stream:
        print(line[12:], file=stream)
    with pytest.raises(McuCrashed, match='third'):
        guard.check()


def test_foreign_recovery_cannot_hide_a_journal_fault(leased):
    ctx, flag = leased
    flag.write_text(json.dumps(event(channel='probe-cli', event_id='watchdog')))
    with flag.with_name('events.jsonl').open('w') as stream:
        print(json.dumps(event(event='fault')), file=stream)
        print(json.dumps(dict(event='mcu-crash-recovered', session='other', event_id='example')), file=stream)
    with pytest.raises(Failure, match='foreign'):
        ctx.resources.crash_guard.check()


@pytest.mark.parametrize('fields', [dict(lease='other'), dict(session='prior'), dict(phase='restore')])
def test_foreign_journal_fault_is_not_a_product_crash(leased, fields):
    ctx, flag = leased
    flag.write_text(json.dumps(event(channel='cpu-console')))
    flag.with_name('events.jsonl').write_text(json.dumps(event(event='fault', **fields)) + '\n')
    with pytest.raises(Failure, match='foreign'):
        ctx.resources.crash_guard.check()


def test_slow_stdin_across_wait_slice(leased, tmp_path):
    ctx, _ = leased
    ssh(tmp_path, 'import sys,time; time.sleep(1.2); print(len(sys.stdin.buffer.read()))')
    data = b'ab' * 1024**2
    proc = ctx.resources.shell.run(['true'], 'stdin', input=data, timeout=3)
    assert int(proc.stdout) == len(data)


def test_foreign_flag_is_not_a_product_crash(leased):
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
