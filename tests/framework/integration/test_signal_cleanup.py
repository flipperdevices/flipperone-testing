"""PIN-04: one signal reaches cleanup with no surviving child (research pin tests P-05 and P-08).

P-05: today's runner, started as a file with a load that ignores SIGTERM and forks a
grandchild that ignores it too, stops the whole load group on one SIGTERM and leaves a
non-pass stage document. Two signals in a row are pinned as strict expected failures:
the second one aborts the group cleanup before SIGKILL, so the load survives today.

Every device file is started only through tests/framework/fakes/device_signals.py, so
a later phase that moves a file retargets that fake and must pass these pins unedited;
the only edit allowed is removing a strict marker once its phase fixes the defect.
"""
import json
import signal
import time

import pytest

from tests.framework.fakes.device_signals import (RUNNER_EXIT_TIMEOUT, SETTLE_SECONDS, SIGNAL_GAP, alive,
                                                  kill_recorded, start_runner_load)

RUNNER_DEFECT = ('Known defect: a second signal during cleanup aborts terminate_group before SIGKILL and the '
                 'load keeps running; fixed in Phase 4 (TOOL-04)')


def guarded(request, running):
    """Register the teardown that kills every recorded fake before the test signals anything."""
    request.addfinalizer(lambda: kill_recorded(running))
    return running


def survivors(running):
    time.sleep(SETTLE_SECONDS)
    return [pid for pid in running.pids() if alive(pid)]


def test_runner_single_sigterm_stops_the_load_group(request, tmp_path):
    running = guarded(request, start_runner_load(tmp_path))
    assert len(running.pids()) == 2, running.pids()
    running.process.send_signal(signal.SIGTERM)
    code = running.process.wait(timeout=RUNNER_EXIT_TIMEOUT)
    assert code != 0, running.output()
    # The input of this pin: the load received the group SIGTERM and ignored it,
    # so only the SIGKILL that follows can have ended it.
    assert 'term' in running.events(), running.events()
    assert survivors(running) == []
    assert running.document.exists(), running.output()
    assert json.loads(running.document.read_text())['status'] != 'pass'


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=RUNNER_DEFECT)
@pytest.mark.parametrize('first, second', [(signal.SIGTERM, signal.SIGTERM), (signal.SIGHUP, signal.SIGTERM)],
                         ids=['sigterm-sigterm', 'sighup-sigterm'])
def test_runner_two_signals_still_stop_the_load_group(request, tmp_path, first, second):
    running = guarded(request, start_runner_load(tmp_path))
    running.process.send_signal(first)
    time.sleep(SIGNAL_GAP)
    running.process.send_signal(second)
    running.process.wait(timeout=RUNNER_EXIT_TIMEOUT)
    assert survivors(running) == []
