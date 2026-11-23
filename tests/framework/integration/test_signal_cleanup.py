"""PIN-04: one signal reaches cleanup with no surviving child (research pin tests P-05 and P-08).

P-05: today's runner, started as a file with a load that ignores SIGTERM and forks a
grandchild that ignores it too, stops the whole load group on one SIGTERM or one SIGHUP
and leaves a non-pass stage document. Two signals in a row are pinned as strict expected failures:
the second one aborts the group cleanup before SIGKILL, so the load survives today.

P-08: the two family files whose SIGTERM handler lives only in their ``__main__``
block (the mediabox scenario and the profile lifecycle), each started as a file from
an empty directory, reach their cleanup step on one SIGTERM and leave no child alive.
Two SIGTERMs in a row are pinned as strict expected failures: the handler raises on
every delivery, so the second one aborts the cleanup the first one started.

Every device file is started only through tests/framework/fakes/device_signals.py, so
a later phase that moves a file retargets that fake and must pass these pins unedited;
the only edit allowed is removing a strict marker once its phase fixes the defect.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import pytest

from tests.framework.fakes import frozen
from tests.framework.fakes.device_root import FakeRoot, delivered_files, device_closure, write_interpreter
from tests.framework.fakes.device_signals import start_family_scenario, start_runner_load
from tests.framework.fakes.frozen import guard, signal_tools, standalone
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.standalone import STANDALONE_PROBE, closure_differences, foreign_imports
from tests.framework.fakes.frozen.signal_tools import (FAMILY_EXIT_TIMEOUT, RUNNER_EXIT_TIMEOUT, SETTLE_SECONDS,
                                                       SIGNAL_GAP, START_TIMEOUT, alive, kill_recorded,
                                                       wait_for_line)

FROZEN = Path(frozen.__file__).parent

RUNNER_DEFECT = ('Known defect: a second signal during cleanup aborts terminate_group before SIGKILL and the '
                 'load keeps running; fixed in Phase 4 (TOOL-04)')
FAMILY_DEFECT = ('Known defect: the __main__ handler raises on every SIGTERM, so a second one aborts the cleanup '
                 'the first started (product: the cleanup step fails; profile: the cleanup step passes but the '
                 'TERM-ignoring btrfs send survives, because stop_process was aborted before its SIGKILL); '
                 'fixed in Phase 7 (SPLIT-02)')
# The events, new after the first SIGTERM, that show its cleanup is under way: the unit start
# was requested; or the owned group is being stopped or the volume released (any correct stop
# produces one of them, whether it sends SIGTERM first or SIGKILL at once).
CLEANUP_UNDER_WAY = {'product': ('start',), 'profile': ('term', 'umount', 'detach')}


# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'signal_tools.py': '7b94ace5856484d155c33339d63d8ca64e59b54bb1449268836f4b7cf0baabaa',
    'standalone.py': '8229a627583583e30a0f3e5f33470631e505669ff002b07dc3099b160658dbbc',
}
FROZEN_MODULES = (frozen, guard, signal_tools, standalone)


def check_frozen_contract():
    """Every frozen file is unchanged and still holds what it defines (no adapter rebound a name)."""
    digests = {name: hashlib.sha256((FROZEN / name).read_bytes()).hexdigest() for name in FROZEN_DIGESTS}
    assert digests == FROZEN_DIGESTS
    rebound = {module.__name__: rebound_names(module) for module in FROZEN_MODULES}
    assert {name: names for name, names in rebound.items() if names} == {}


@pytest.fixture(scope='module', autouse=True)
def frozen_contract():
    check_frozen_contract()
    yield
    check_frozen_contract()


class DoubleSignalDefect(AssertionError):
    """The known double-signal defect showed itself: the only failure the strict expected failures accept.

    A file that does not start, exits early, misses its ready point or does not exit in
    time raises something else, so it fails the test instead of passing as the defect.
    """


HOST_VAR_TMP = Path('/var/tmp')


@pytest.fixture(autouse=True)
def nothing_left_in_the_hosts_var_tmp():
    """A started file writes only into its fake root: no new ``fone-*`` entry in this machine's /var/tmp."""
    def entries():
        return set(HOST_VAR_TMP.glob('fone-*')) if HOST_VAR_TMP.is_dir() else set()
    before = entries()
    yield
    assert sorted(map(str, entries() - before)) == []


def guarded(request, running):
    """Register the teardown that kills every recorded fake before the test signals anything."""
    request.addfinalizer(lambda: kill_recorded(running))
    return running


def survivors(running):
    time.sleep(SETTLE_SECONDS)
    return [pid for pid in running.pids() if alive(pid)]


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGHUP], ids=['sigterm', 'sighup'])
def test_runner_single_signal_stops_the_load_group(request, tmp_path, sig):
    running = guarded(request, start_runner_load(tmp_path))
    # The load and its TERM-ignoring grandchild are running.
    assert len(running.pids()) >= 2, running.pids()
    running.process.send_signal(sig)
    code = running.process.wait(timeout=RUNNER_EXIT_TIMEOUT)
    assert code != 0, running.output()
    assert survivors(running) == []
    assert running.document.exists(), running.output()
    assert json.loads(running.document.read_text())['status'] != 'pass'


@pytest.mark.xfail(strict=True, raises=DoubleSignalDefect, reason=RUNNER_DEFECT)
@pytest.mark.parametrize('first, second', [(signal.SIGTERM, signal.SIGTERM), (signal.SIGHUP, signal.SIGTERM)],
                         ids=['sigterm-sigterm', 'sighup-sigterm'])
def test_runner_two_signals_still_stop_the_load_group(request, tmp_path, first, second):
    running = guarded(request, start_runner_load(tmp_path))
    # Started and at its signalled point: outside the defect, so a failure here fails the test.
    assert running.process.poll() is None and len(running.pids()) >= 2, running.output()
    running.process.send_signal(first)
    time.sleep(SIGNAL_GAP)
    running.process.send_signal(second)
    running.process.wait(timeout=RUNNER_EXIT_TIMEOUT)
    left = survivors(running)
    if left:
        raise DoubleSignalDefect(f'the load group survived two signals: {left}')


@pytest.mark.parametrize('family', ['product', 'profile'])
def test_family_file_single_sigterm_reaches_cleanup(request, tmp_path, family):
    running = guarded(request, start_family_scenario(tmp_path, family))
    before = running.events()
    running.process.send_signal(signal.SIGTERM)
    running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    # An interrupted scenario is a failed one, and its cleanup step ran and passed.
    assert running.failed(), running.output()
    assert running.cleanup_outcome() == 'passed', running.output()
    events = running.events()
    assert events[:len(before)] == before, events
    # The inputs of this pin, from what the fakes recorded.
    if family == 'product':
        # Kodi's stop was requested before the signal and its start only after it.
        assert 'stop' in before and 'start' not in before, before
        assert 'start' in events[len(before):], events
    else:
        # The loop device was detached and the filesystems unmounted (how many unmounts is not the contract).
        assert 'detach' in events and 'umount' in events, events
        # The disposable image lived in the fake root, and nothing of it is left there.
        image = Path((running.work / 'loop-image').read_text())
        assert image.resolve().is_relative_to(running.root.root), image
        assert list(running.root.path('/var/tmp').iterdir()) == []
    assert survivors(running) == []


@pytest.mark.xfail(strict=True, raises=DoubleSignalDefect, reason=FAMILY_DEFECT)
@pytest.mark.parametrize('family', ['product', 'profile'])
def test_family_file_two_sigterms_still_complete_cleanup(request, tmp_path, family):
    running = guarded(request, start_family_scenario(tmp_path, family))
    # Started and at its signalled point: outside the defect, so a failure here fails the test.
    assert running.process.poll() is None, running.output()
    before = len(running.events())
    running.process.send_signal(signal.SIGTERM)
    # RuntimeError at once if the file exits before its cleanup is under way.
    wait_for_line(running.events_file, CLEANUP_UNDER_WAY[family], START_TIMEOUT, running.process, after=before)
    running.process.send_signal(signal.SIGTERM)
    running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    outcome, left = running.cleanup_outcome(), survivors(running)
    if outcome != 'passed' or left:
        raise DoubleSignalDefect(f'cleanup step {outcome!r}, surviving fakes {left}\n{running.output()}')


DEVICE_FILES = ['workloads.py', 'product_features.py', 'profile_features.py']


@pytest.mark.parametrize('name', DEVICE_FILES)
def test_started_file_imports_only_the_dut_standard_library_and_its_closure(name):
    # On the DUT these files meet no package: only Python 3.13's standard library and the
    # siblings delivered with them. No dynamic import or exec/eval either (none today).
    main, *siblings = device_closure(name)
    names = [sibling.stem for sibling in siblings]
    for path in (main, *siblings):
        assert foreign_imports(path.read_text(), names) == [], path


@pytest.mark.parametrize('name', DEVICE_FILES)
def test_the_closure_is_what_the_host_delivers(tmp_path, name):
    # The siblings the pins copy beside a started file are the ones the real host code ships.
    assert closure_differences(delivered_files(name, tmp_path), device_closure(name)) == []


def test_files_started_as_files_cannot_see_this_checkout(tmp_path):
    # Non-vacuity of the standalone runs: the interpreter they start through hides the editable install.
    interpreter = write_interpreter(tmp_path / 'interpreter', FakeRoot(tmp_path / 'root'))
    alone = tmp_path / 'alone'
    alone.mkdir()
    (alone / 'probe.py').write_text(STANDALONE_PROBE)
    proc = subprocess.run([str(interpreter / 'python3'), str(alone / 'probe.py')], cwd=alone,
                          env={'PATH': os.environ.get('PATH', '')}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout.splitlines()[-1]) == {'visible': [], 'site': False}


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()
