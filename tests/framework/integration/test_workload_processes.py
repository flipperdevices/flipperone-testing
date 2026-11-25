import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import pytest

from fone_testing.platforms.linux.scenarios import scenario_reply
from fone_testing.platforms.linux.tools import StressNg
from fone_testing.platforms.linux.workloads import command_plan
from tests.framework.fakes import scenario_loader
from tests.framework.fakes.device_root import FakeRoot, device_closure, write_interpreter
from tests.framework.fakes.device_signals import Running
from tests.framework.fakes.frozen.signal_tools import (SETTLE_SECONDS, START_TIMEOUT, alive, kill_recorded,
                                                       wait_for_line, write_signal_tools)

# The stage services every stage scenario shares, loaded the DUT way.
watchdog = scenario_loader.load('_watchdog')


class DutRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_command_failure_and_missing_dependency_are_not_passes(self):
        with self.assertRaisesRegex(watchdog.StageFailure, "exited 4"):
            watchdog.run_command([sys.executable, "-c", "raise SystemExit(4)"], 3, self.root / "skip.log")
        with self.assertRaises(watchdog.StageFailure) as caught:
            watchdog.run_command(["fone-nightly-does-not-exist"], 3, self.root / "missing.log")
        self.assertEqual(caught.exception.status, "missing_dependency")

    def test_timeout_kills_a_process_which_ignores_term(self):
        program = "import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print(os.getpid(),flush=True); time.sleep(30)"
        log = self.root / "timeout.log"
        started = time.monotonic()
        with self.assertRaises(watchdog.StageFailure) as caught:
            watchdog.run_command([sys.executable, "-u", "-c", program], .3, log)
        self.assertEqual(caught.exception.status, "timeout")
        self.assertLess(time.monotonic() - started, 5)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(log.read_text().strip()), 0)

    def test_successful_leader_does_not_leave_its_descendant_running(self):
        heartbeat = self.root / "heartbeat"
        child = ("import signal,time; from pathlib import Path; "
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
                 f"p=Path({str(heartbeat)!r}); "
                 "\nwhile True:\n with p.open('a') as f: f.write('x')\n time.sleep(.02)\n")
        parent = ("import subprocess,sys,time; "
                  f"subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(.2)")
        watchdog.run_command([sys.executable, "-c", parent], 4, self.root / "parent.log")
        before = heartbeat.stat().st_size
        time.sleep(.15)
        self.assertEqual(heartbeat.stat().st_size, before)

    def test_active_child_is_stopped_on_thermal_or_boot_monitor_failure(self):
        for index, reason in enumerate(("Thermal limit reached", "DUT boot_id changed during the stage")):
            with self.subTest(reason=reason):
                monitor = SimpleNamespace(error=None)
                log = self.root / f"monitor-{index}.log"
                def fail_after_child_starts():
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if log.exists() and log.read_text().strip():
                            monitor.error = reason
                            return
                        time.sleep(.01)
                watcher = threading.Thread(target=fail_after_child_starts)
                watcher.start()
                program = "import os,time; print(os.getpid(),flush=True); time.sleep(30)"
                try:
                    with self.assertRaisesRegex(watchdog.StageFailure, reason):
                        watchdog.run_command([sys.executable, "-u", "-c", program], 5, log, monitor)
                finally:
                    watcher.join(timeout=4)
                self.assertFalse(watcher.is_alive())
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(log.read_text().strip()), 0)


# The launcher's lifetime rules as real processes: the stdout lease, flag-only signal
# handlers and its exit codes. The launcher closure (launcher.py and _watchdog.py) is
# started through the interpreter fake with /proc and /sys under a fake root; no device,
# root or network is needed.

BOOT = 'lease-boot'


def runner_root(work, *, baseline=True):
    """A fake DUT root with one boot id and one thermal zone, and results/ with a passed baseline."""
    root = FakeRoot(work / 'root')
    root.path('/proc/sys/kernel/random').mkdir(parents=True)
    root.path('/proc/sys/kernel/random/boot_id').write_text(BOOT + '\n')
    zone = root.path('/sys/class/thermal/thermal_zone0')
    zone.mkdir(parents=True)
    (zone / 'temp').write_text('42000\n')
    (zone / 'type').write_text('soc\n')
    results = work / 'results'
    if baseline:
        results.mkdir()
        (results / 'baseline.json').write_text(json.dumps({'status': 'pass', 'boot_id': BOOT}))
    return root, results


def _start(work, root, files, args, *, stdout, stdin=None, path=()):
    """``files`` ({name: source}) copied alone into ``work``; the first started as ``python3 <copy> <args>``.

    The started file runs in its own session. ``stdin`` is bytes, written and closed, or a
    descriptor (int) the caller keeps writing to.
    """
    interpreter = write_interpreter(work / 'interpreter', root)
    for name, source in files.items():
        shutil.copyfile(source, work / name)
    copy = work / next(iter(files))
    env = {'PATH': os.pathsep.join([*map(str, path), str(interpreter), os.environ.get('PATH', os.defpath)])}
    descriptor = isinstance(stdin, int)
    with open(work / 'stderr.txt', 'wb') as stderr:
        process = subprocess.Popen([str(interpreter / 'python3'), str(copy), *args], cwd=work, env=env,
                                   stdin=stdin if descriptor else subprocess.PIPE if stdin is not None
                                   else subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, start_new_session=True)
    if stdin is not None and not descriptor:
        process.stdin.write(stdin)
        process.stdin.close()
    return Running(process, work, root)


def start_scenario(work, root, name, args, **options):
    """Scenario ``name`` with its closure copied alone into ``work``, started as ``python3 <name>.py <args>``."""
    return _start(work, root, {path.name: path for path in device_closure(name + '.py')}, args, **options)


def last_line(text, code):
    """The reply envelope a stage printed last, checked against its exit ``code`` by the host's one parser."""
    return scenario_reply(text.encode(), code, 'dut-stage')


def stdout_channel(kind):
    """``(reader fd, writer fd)`` for the runner's stdout: a pipe, as OpenSSH gives it, or a socket pair."""
    if kind == 'pipe':
        return os.pipe()
    reader, writer = socket.socketpair()
    return reader.detach(), writer.detach()


@pytest.mark.parametrize('kind', ['pipe', 'socket'])
def test_lease_stops_the_load_group_when_the_stdout_reader_disappears(tmp_path, kind):
    work = tmp_path.resolve()
    root, results = runner_root(work)
    tools = write_signal_tools(work, ['stress-ng'])
    plan = json.dumps({**command_plan([StressNg().cpu(120)]), 'output': str(results)}).encode()
    read_end, write_end = stdout_channel(kind)
    open_fds = [read_end, write_end]
    running = None
    try:
        running = start_scenario(work, root, 'launcher', ['launch', 'cpu'], stdout=write_end, stdin=plan,
                                 path=[tools])
        os.close(write_end)
        open_fds.remove(write_end)
        # The TERM-ignoring load and its TERM-ignoring grandchild run; only SIGKILL ends them.
        wait_for_line(running.events_file, 'started', START_TIMEOUT, running.process)
        assert running.process.poll() is None and len(running.pids()) >= 2, running.output()
        os.close(read_end)
        open_fds.remove(read_end)
        code = running.process.wait(timeout=10)
        assert code == 1, running.output()
        time.sleep(SETTLE_SECONDS)
        assert [pid for pid in running.pids() if alive(pid)] == []
        document = json.loads((results / 'cpu.json').read_text())
        assert document['status'] == 'interrupted', document
        assert 'stdout reader' in document['error'], document
    finally:
        for fd in open_fds:
            os.close(fd)
        if running is not None:
            kill_recorded(running)


# What poll() reports on the armed lease descriptor (E2 of the Phase 4 review): Linux, the DUT,
# reports a pipe whose reader closed as POLLERR, macOS as POLLHUP; a closed socket peer is POLLHUP
# on both. The real-pipe test above only sees this machine's condition, so each is fed here.
POLL_CONDITIONS = {
    'linux-pipe-reader-gone': (select.POLLERR | select.POLLOUT, True),
    'macos-pipe-or-socket-reader-gone': (select.POLLHUP | select.POLLOUT, True),
    'descriptor-closed': (select.POLLNVAL, True),
    'reader-present': (select.POLLOUT, False),
    'reader-present-pipe-full': (0, False),
}


@pytest.mark.parametrize('kind', ['fifo', 'socket'])
@pytest.mark.parametrize('condition', POLL_CONDITIONS)
def test_reader_gone_reads_each_poll_condition(monkeypatch, kind, condition):
    events, gone = POLL_CONDITIONS[condition]

    class Poll:
        def register(self, fd, mask):
            assert (fd, mask) == (watchdog.LEASE_FD, select.POLLOUT)

        def poll(self, timeout):
            assert timeout == 0
            return [(watchdog.LEASE_FD, events)] if events else []

    monkeypatch.setattr(watchdog.select, 'poll', Poll)
    monkeypatch.setattr(watchdog, 'stdout_kind', lambda: kind)
    monkeypatch.setattr(watchdog, 'lease_armed', True)
    assert watchdog.reader_gone() is gone
    # An unarmed lease, or a stdout that is no channel, never trips.
    monkeypatch.setattr(watchdog, 'lease_armed', False)
    assert watchdog.reader_gone() is False
    monkeypatch.setattr(watchdog, 'lease_armed', True)
    monkeypatch.setattr(watchdog, 'stdout_kind', lambda: 'file')
    assert watchdog.reader_gone() is False


def test_non_launch_stage_completes_normally_with_a_pipe_as_stdout(tmp_path):
    work = tmp_path.resolve()
    root, results = runner_root(work, baseline=False)
    for name, text in {'meminfo': 'MemTotal: 4000000 kB', 'cpuinfo': 'processor\t: 0', 'cmdline': 'console=ttyS0',
                       'mounts': '/dev/root / ext4 rw 0 0', 'uptime': '12.00 40.00'}.items():
        root.path('/proc/' + name).write_text(text + '\n')
    tools = work / 'bin'
    tools.mkdir()
    dmesg = tools / 'dmesg'
    dmesg.write_text("#!/bin/sh\nprintf '[    0.000000] Booting Linux on physical CPU 0x0\\n"
                     "[    0.100000] Machine model: Flipper One\\n'\n")
    dmesg.chmod(0o755)
    read_end, write_end = os.pipe()
    chunks = []
    reader = threading.Thread(target=lambda: chunks.extend(iter(lambda: os.read(read_end, 65536), b'')))
    running = None
    try:
        running = start_scenario(work, root, 'health', ['baseline'], stdout=write_end,
                                 stdin=json.dumps({'output': str(results)}).encode(), path=[tools])
        os.close(write_end)
        write_end = None
        # The test keeps reading for as long as the stage writes: the lease stays satisfied.
        reader.start()
        code = running.process.wait(timeout=60)
        reader.join(timeout=10)
        assert code == 0, (work / 'stderr.txt').read_text()
        reply = last_line(b''.join(chunks).decode(), code)
        assert reply['value']['status'] == 'pass', reply
        assert reply['diagnostics']['lease'] == {'state': 'armed', 'stdout': 'fifo'}
        document = json.loads((results / 'baseline.json').read_text())
        assert document['status'] == 'pass' and 'lease' not in document, document
    finally:
        if write_end is not None:
            os.close(write_end)
        if running is not None and running.process.poll() is None:
            running.process.kill()
            running.process.wait(timeout=30)
        reader.join(timeout=10)
        os.close(read_end)


def test_lease_never_trips_on_a_regular_file_stdout(tmp_path):
    work = tmp_path.resolve()
    root, results = runner_root(work)
    plan = {**command_plan([{'argv': [sys.executable, '-c', 'import time; time.sleep(1)'], 'timeout_seconds': 30}]),
            'output': str(results)}
    with open(work / 'stdout.txt', 'wb') as stdout:
        running = start_scenario(work, root, 'launcher', ['launch', 'cpu'], stdout=stdout,
                                 stdin=json.dumps(plan).encode())
    try:
        code = running.process.wait(timeout=60)
    finally:
        kill_recorded(running)
    assert code == 0, running.output()
    reply = last_line((work / 'stdout.txt').read_text(), code)
    assert reply['value']['status'] == 'pass', reply
    assert reply['diagnostics']['lease'] == {'state': 'off', 'stdout': 'file'}, reply
    document = json.loads((results / 'cpu.json').read_text())
    # The lease is reported in the reply only; the stage document is the report contract.
    assert document['status'] == 'pass' and 'lease' not in document, document


@pytest.fixture
def stop_cleared():
    """STOP is module state of the shared _watchdog module: no test may leave it set."""
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()
    yield
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()


def test_stop_flag_interrupts_run_command_without_raising_from_the_handler(tmp_path, stop_cleared):
    installed = {}

    def prepare(argv, lease):
        # Stands in for a stage: it only records the handlers serve installed around it.
        installed.update({sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)})
        return 0
    assert watchdog.serve(['launch', 'cpu'], prepare) == 0
    handler = installed[signal.SIGTERM]
    assert set(installed.values()) == {handler}
    assert signal.getsignal(signal.SIGTERM) is not handler
    assert handler(signal.SIGTERM, None) is None
    assert handler(signal.SIGHUP, None) is None
    assert watchdog.STOP.is_set() and watchdog.STOP_SIGNALS == [signal.SIGTERM]
    marker = tmp_path / 'started'
    with pytest.raises(watchdog.StageFailure) as caught:
        watchdog.run_command([sys.executable, '-c', f'open({str(marker)!r}, "w").close()'], 5, tmp_path / 'stop.log')
    assert caught.value.status == 'interrupted'
    assert str(caught.value) == f'Runner interrupted by signal {int(signal.SIGTERM)}'
    # Refused before its log was opened, so before any process: a killed start leaves the log.
    assert not marker.exists() and not (tmp_path / 'stop.log').exists()


def test_second_signal_during_cleanup_does_not_skip_the_kill(tmp_path, stop_cleared):
    program = ('import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
               'print(os.getpid(),flush=True); time.sleep(60)')
    log = tmp_path / 'child.log'
    pids = []

    def signal_twice():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (log.exists() and log.read_text().strip()):
            time.sleep(0.01)
        if not (log.exists() and log.read_text().strip()):
            return
        pids.append(int(log.read_text().strip()))
        os.kill(os.getpid(), signal.SIGTERM)
        # Well inside terminate_group's 2 s grace: the child ignores SIGTERM, so only SIGKILL ends it.
        time.sleep(0.5)
        os.kill(os.getpid(), signal.SIGTERM)

    previous = signal.signal(signal.SIGTERM, watchdog.stop_requested)
    thread = threading.Thread(target=signal_twice)
    try:
        thread.start()
        with pytest.raises(watchdog.StageFailure) as caught:
            watchdog.run_command([sys.executable, '-u', '-c', program], 30, log)
        thread.join(timeout=10)
        assert caught.value.status == 'interrupted'
        assert len(pids) == 1, log.read_text()
        with pytest.raises(ProcessLookupError):
            os.kill(pids[0], 0)
    finally:
        thread.join(timeout=10)
        signal.signal(signal.SIGTERM, previous)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def unread(fd):
    """Bytes still waiting in the pipe whose read end is ``fd``."""
    return struct.unpack('i', fcntl.ioctl(fd, termios.FIONREAD, b'\0' * 4))[0]


def test_a_sigterm_while_the_request_stream_stays_open_ends_within_a_second(tmp_path):
    work = tmp_path.resolve()
    root, results = runner_root(work)
    plan = json.dumps({**command_plan([{'argv': [sys.executable, '-c', 'pass'], 'timeout_seconds': 30}]),
                       'output': str(results)}).encode()
    # The test keeps its own read end: it only asks the pipe how much is unread, so the
    # started file sees no EOF for as long as the write end stays open.
    read_end, write_end = os.pipe()
    running = None
    try:
        with open(work / 'stdout.txt', 'wb') as stdout:
            running = start_scenario(work, root, 'launcher', ['launch', 'cpu'], stdout=stdout, stdin=read_end)
        os.write(write_end, plan[:len(plan) // 2])
        # The half plan is consumed once the request read began, after the stop handlers were installed.
        deadline = time.monotonic() + START_TIMEOUT
        while unread(read_end) and running.process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert unread(read_end) == 0 and running.process.poll() is None, running.output()
        os.kill(running.process.pid, signal.SIGTERM)
        try:
            code = running.process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pytest.fail('a SIGTERM during the request read did not end the launcher within 1.0 s')
        assert code == 1, running.output()
        reply = last_line((work / 'stdout.txt').read_text(), code)
        assert reply['value']['status'] == 'interrupted' and reply['value']['stage'] == 'cpu', reply
        assert sorted(path.name for path in results.iterdir()) == ['baseline.json']
    finally:
        os.close(read_end)
        os.close(write_end)
        if running is not None:
            if running.process.poll() is None:
                try:
                    os.killpg(running.process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            kill_recorded(running)


def test_a_request_that_never_ends_is_refused_after_its_deadline(monkeypatch, tmp_path, stop_cleared):
    launcher = scenario_loader.load('launcher')
    results = tmp_path / 'results'
    read_end, write_end = os.pipe()
    lock = threading.Lock()
    closed = []

    def close_writer():
        with lock:
            if not closed:
                closed.append(True)
                os.close(write_end)
    # Ends a read that ignores the deadline, so a regression fails below instead of hanging.
    guard = threading.Timer(5, close_writer)
    monkeypatch.setattr(watchdog, 'REQUEST_SECONDS', 0.3)
    try:
        os.write(write_end, json.dumps({'output': str(results)}).encode()[:-1])
        guard.start()
        reply = io.StringIO()
        with open(read_end, closefd=False) as stdin, mock.patch.object(sys, 'stdin', stdin), \
                contextlib.redirect_stdout(reply):
            started = time.monotonic()
            code = launcher.main(['launch', 'cpu'])
            elapsed = time.monotonic() - started
        assert code == 2
        assert elapsed < 2, elapsed
        envelope = last_line(reply.getvalue(), code)
        assert envelope['value']['status'] == 'refused' and '0.3 seconds' in envelope['error'], envelope
        assert not results.exists()
    finally:
        guard.cancel()
        guard.join()
        close_writer()
        os.close(read_end)


def exit_code_cases():
    def plan(*argv, timeout=30):
        # A dict gets the results directory as its output in the test; text is sent as it is.
        return command_plan([{'argv': [sys.executable, '-c', *argv], 'timeout_seconds': timeout}])
    launch = ['launch', 'cpu']
    return {
        'pass': (launch, plan('pass'), 0),
        'command-exits-255': (launch, plan('raise SystemExit(255)'), 1),
        'command-exits-97': (launch, plan('raise SystemExit(97)'), 1),
        'refused-plan': (launch, plan('pass', timeout=36000), 2),
        'not-json-plan': (launch, '{not json', 2),
        # A refusal, not a traceback: deep nesting raises RecursionError while decoding.
        'deeply-nested-plan': (launch, '{"commands": ' + '[' * 20000 + ']' * 20000 + '}', 2),
        'not-utf8-plan': (launch, b'{"commands": "\xff"}', 2),
        'top-level-array-plan': (launch, '[]', 2),
        # The old cpu subcommand is gone: its argv is now an unknown word, refused.
        'usage-error': (['cpu', '--seconds', '120'], None, 2),
        # launch takes no option: its thermal limit is in the plan only.
        'max-temp-mc-flag-with-launch': (['--max-temp-mc', '90000', *launch], plan('pass'), 2),
    }


EXIT_CODE_CASES = exit_code_cases()


@pytest.mark.parametrize('case', EXIT_CODE_CASES)
def test_runner_exit_codes_are_only_0_1_or_2(tmp_path, case):
    args, stdin, expected = EXIT_CODE_CASES[case]
    work = tmp_path.resolve()
    root, results = runner_root(work)
    if isinstance(stdin, dict):
        stdin = json.dumps({**stdin, 'output': str(results)})
    with open(work / 'stdout.txt', 'wb') as stdout:
        running = start_scenario(work, root, 'launcher', args, stdout=stdout,
                                 stdin=stdin.encode() if isinstance(stdin, str) else stdin)
    try:
        code = running.process.wait(timeout=60)
    finally:
        kill_recorded(running)
    assert code in (0, 1, 2) and code == expected, running.output()
    text = (work / 'stdout.txt').read_text()
    if text.strip():
        assert isinstance(last_line(text, code), dict), text
    if expected == 2:
        # A refused plan or argv always gets its reply.
        assert last_line(text, code)['value']['status'] == 'refused', text
