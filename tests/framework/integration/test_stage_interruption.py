"""SC4 off-device: an interrupted storage or selftest stage leaves nothing of its load behind.

The bench's stages experiment (D-02) on this machine: a TERM-ignoring load that forks a
TERM-ignoring child is dead within 2.5 s of the stop or of the controller's disappearance,
the stage exits within 5 s, and nothing it created survives. Storage runs in-process on the
golden adapter's fake DUT (device_stages.StageRoot), whose patches stand in for the block
device checks the interpreter fake does not remap; kselftest runs as a file through the
interpreter fake, as the bench starts it. Every load runs in its own session and is reaped
by pid and process group in a finally.
"""
import json
import os
import signal
import sys
import threading
import time

import pytest

from tests.framework.fakes import scenario_loader
from tests.framework.fakes.device_stages import StageRoot, reap, recorded, stubborn_load
from tests.framework.fakes.frozen.signal_tools import START_TIMEOUT, alive, kill_recorded
from tests.framework.integration.test_workload_processes import last_line, runner_root, start_scenario

watchdog = scenario_loader.load('_watchdog')

REFERENCE = '.storage-reference.bin'
LOAD_GONE_SECONDS, STAGE_EXIT_SECONDS = 2.5, 5
ERRORS = {'stop': f'Runner interrupted by signal {int(signal.SIGTERM)}',
          'sigterm': f'Runner interrupted by signal {int(signal.SIGTERM)}',
          'reader-gone': 'Controller connection lost: the stdout reader is gone'}
SELFTEST = 'pidfd/pidfd_open_test'


@pytest.fixture(autouse=True)
def stop_cleared():
    """STOP is module state of the shared _watchdog: the in-process stop must not reach a later test."""
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()
    yield
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()


def group_gone(leader):
    """No process is left in the group of ``leader`` (the load started in its own session)."""
    try:
        os.killpg(leader, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        # Darwin answers EPERM for a group whose members are all zombies.
        return False
    return False


def wait_gone(pids, since, seconds=10):
    """The time at which every recorded load pid and its group were gone (or the bound ran out)."""
    while time.monotonic() < since + seconds:
        if not any(alive(pid) for pid in pids) and group_gone(pids[0]):
            break
        time.sleep(0.02)
    return time.monotonic()


@pytest.mark.parametrize('trigger', ['stop', 'reader-gone'])
def test_interrupted_storage_scenario_leaves_no_load_scratch_or_reference(tmp_path, trigger):
    stages = StageRoot(tmp_path / 'stage-root')
    stages.baseline()
    pids = tmp_path / 'pids.txt'
    # fio stands in: it keeps appending to its job file in the scratch directory until SIGKILL.
    stages.tool('fio', stubborn_load(pids))
    request = {'size_mib': 1, 'timeout': 60, 'retain_reference': True, 'reference_name': REFERENCE}
    lost = threading.Event()
    fired = {}

    def interrupt():
        deadline = time.monotonic() + 30
        while not list(stages.results.glob('fone-nightly-fio-*/data.bin')) and time.monotonic() < deadline:
            time.sleep(0.02)
        fired.update(writing=bool(list(stages.results.glob('fone-nightly-fio-*/data.bin'))),
                     pids=recorded(pids), at=time.monotonic())
        if trigger == 'stop':
            watchdog.stop_requested(int(signal.SIGTERM), None)
        else:
            lost.set()
        fired['gone'] = wait_gone(fired['pids'], fired['at']) if fired['pids'] else time.monotonic()

    thread = threading.Thread(target=interrupt, daemon=True)
    try:
        thread.start()
        # The lease as this test drives it: the controller is gone once ``lost`` is set.
        code, reply = stages.run('storage', ['ufs'], request, patches=[(watchdog, 'reader_gone', lost.is_set)])
        returned = time.monotonic()
        thread.join(timeout=60)
        assert fired['writing'] and len(fired['pids']) == 2, fired
        assert fired['gone'] - fired['at'] <= LOAD_GONE_SECONDS, fired
        assert [pid for pid in recorded(pids) if alive(pid)] == [] and group_gone(fired['pids'][0])
        assert returned - fired['at'] < STAGE_EXIT_SECONDS
        assert (code, reply['value']['status'], reply['error']) == (1, 'interrupted', ERRORS[trigger]), reply
        # No scratch directory under the storage root (the results filesystem), no pending
        # directory and no reference file; the stage file records the interruption without one.
        names = sorted(path.name for path in stages.results.iterdir())
        assert not [name for name in names if name.startswith(('fone-nightly-fio-', '.storage-reference'))], names
        document = json.loads((stages.results / 'storage.json').read_text())
        assert (document['status'], document['error']) == ('interrupted', ERRORS[trigger])
        assert 'reference' not in document and 'reference' not in reply['value']
    finally:
        lost.set()
        thread.join(timeout=60)
        reap(recorded(pids))


@pytest.mark.parametrize('trigger', ['sigterm', 'reader-gone'])
def test_interrupted_kselftest_kills_a_forking_term_ignoring_binary(tmp_path, trigger):
    work = tmp_path.resolve()
    root, results = runner_root(work)
    # The prepared binary ignores SIGTERM and forks a TERM-ignoring child; both record into
    # <work>/pids.txt, which Running.pids and kill_recorded read.
    selftests = work / 'fone-pin-fake-bin'
    binary = selftests / SELFTEST
    binary.parent.mkdir(parents=True)
    binary.write_text('#!' + sys.executable + ' -I\n' + stubborn_load(work / 'pids.txt'))
    binary.chmod(0o755)
    request = json.dumps({'output': str(results), 'selftest_dir': str(selftests), 'test': SELFTEST}).encode()
    open_fds = []
    running = None
    try:
        if trigger == 'sigterm':
            with open(work / 'stdout.txt', 'wb') as stdout:
                running = start_scenario(work, root, 'kselftest', ['run'], stdout=stdout, stdin=request)
        else:
            read_end, write_end = os.pipe()
            open_fds += [read_end, write_end]
            running = start_scenario(work, root, 'kselftest', ['run'], stdout=write_end, stdin=request)
            os.close(write_end)
            open_fds.remove(write_end)
        deadline = time.monotonic() + START_TIMEOUT
        while len(running.pids()) < 2 and running.process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(running.pids()) == 2 and running.process.poll() is None, running.output()
        pids = running.pids()
        at = time.monotonic()
        if trigger == 'sigterm':
            os.kill(running.process.pid, signal.SIGTERM)
        else:
            os.close(read_end)
            open_fds.remove(read_end)
        gone = wait_gone(pids, at)
        code = running.process.wait(timeout=STAGE_EXIT_SECONDS + 5)
        exited = time.monotonic()
        assert gone - at <= LOAD_GONE_SECONDS, (gone - at, [pid for pid in pids if alive(pid)])
        assert exited - at < STAGE_EXIT_SECONDS, exited - at
        assert code == 1, running.output()
        if trigger == 'sigterm':
            reply = last_line((work / 'stdout.txt').read_text(), code)
            assert (reply['value']['status'], reply['error']) == ('interrupted', ERRORS[trigger]), reply
        attempt = json.loads((results / 'selftest-attempts' / (SELFTEST.replace('/', '-') + '.json')).read_text())
        assert (attempt['stage'], attempt['status'], attempt['error']) == ('selftests', 'interrupted', ERRORS[trigger])
    finally:
        for fd in open_fds:
            os.close(fd)
        if running is not None:
            pids = running.pids()
            if running.process.poll() is None:
                try:
                    os.killpg(running.process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            kill_recorded(running)
            reap(pids)
