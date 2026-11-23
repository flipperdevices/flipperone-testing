"""PIN-04: one signal reaches cleanup with no surviving child (research pin tests P-05 and P-08).

P-05: today's runner, started as a file with a load that ignores SIGTERM and forks a
grandchild that ignores it too, stops the whole load group on one SIGTERM and leaves a
non-pass stage document. Two signals in a row are pinned as strict expected failures:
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
from pathlib import Path
import re
import signal
import time

import pytest

from tests.framework.fakes.device_signals import (FAMILY_EXIT_TIMEOUT, RUNNER_EXIT_TIMEOUT, SETTLE_SECONDS,
                                                  SIGNAL_GAP, START_TIMEOUT, alive, kill_recorded,
                                                  start_family_scenario, start_runner_load, wait_for_line)

FAKES = Path(__file__).resolve().parents[1] / 'fakes'

# sha256 of every frozen-contract segment of the fakes this module depends on.
FROZEN_FAKE_DIGESTS = {
    'device_signals.py:signal-tools': 'fd98a0956bc6849466487ab30ca6459cf4a99498be358b9d838d2ffc3a578ee2',
    'device_signals.py:signal-helpers': '5e7f0d2d61266f8978ea2cadb3c169ccc730cbd4cb28af17476d38e45df3e6e6',
}

MARKER = re.compile(r'# frozen-contract: (begin|end) ([a-z0-9-]+)')

RUNNER_DEFECT = ('Known defect: a second signal during cleanup aborts terminate_group before SIGKILL and the '
                 'load keeps running; fixed in Phase 4 (TOOL-04)')
FAMILY_DEFECT = ('Known defect: the __main__ handler raises on every SIGTERM, so a second one aborts the cleanup '
                 'the first started; fixed in Phase 7 (SPLIT-02)')
CLEANUP_STEPS = {'product': 'Start kodi.service again and observe Kodi running',
                 'profile': 'Unmount the disposable filesystem and detach its loop device'}
# The event that shows the first SIGTERM's cleanup is under way: the unit start was
# requested, or the group stop is waiting on the TERM-ignoring sender.
CLEANUP_UNDER_WAY = {'product': 'start', 'profile': 'term'}


def frozen_segments(path):
    """``{'<file>:<name>': text}`` of every segment between its begin and end markers."""
    segments, name, lines = {}, None, []
    for line in path.read_text(encoding='utf-8').splitlines(keepends=True):
        match = MARKER.fullmatch(line.rstrip('\n'))
        if match is None:
            if name is not None:
                lines.append(line)
            continue
        kind, marker = match.groups()
        key = path.name + ':' + marker
        if kind == 'begin':
            assert name is None and key not in segments, f'unbalanced or repeated frozen segment {key}'
            name, lines = key, []
        else:
            assert name == key, f'frozen segment end {key} does not close {name}'
            segments[key], name = ''.join(lines), None
    assert name is None, f'frozen segment {name} is not closed'
    return segments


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


def cleanup_row(running, family):
    rows = [row for row in running.journal() if row['title'] == CLEANUP_STEPS[family]]
    assert len(rows) == 1, running.journal()
    return rows[0]


@pytest.mark.parametrize('family', ['product', 'profile'])
def test_family_file_single_sigterm_reaches_cleanup(request, tmp_path, family):
    running = guarded(request, start_family_scenario(tmp_path, family))
    before = running.events()
    running.process.send_signal(signal.SIGTERM)
    running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    reply = running.reply()
    assert reply['ok'] is False, reply
    assert 'interrupted' in reply['error'], reply
    assert cleanup_row(running, family)['status'] == 'passed', running.journal()
    events = running.events()
    assert events[:len(before)] == before, events
    # The inputs of this pin, from what the fakes recorded.
    if family == 'product':
        # Kodi's stop was requested before the signal and its start only after it.
        assert 'stop' in before and 'start' not in before, before
        assert 'start' in events[len(before):], events
    else:
        # The TERM-ignoring sender received the group SIGTERM, so only SIGKILL ended it.
        assert 'term' in events, events
        assert 'detach' in events and events.count('umount') == 2, events
        assert sorted(running.root.path('/var/tmp').glob('fone-profile-qa-*')) == []
    assert survivors(running) == []


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=FAMILY_DEFECT)
@pytest.mark.parametrize('family', ['product', 'profile'])
def test_family_file_two_sigterms_still_complete_cleanup(request, tmp_path, family):
    running = guarded(request, start_family_scenario(tmp_path, family))
    running.process.send_signal(signal.SIGTERM)
    wait_for_line(running.events_file, CLEANUP_UNDER_WAY[family], START_TIMEOUT)
    running.process.send_signal(signal.SIGTERM)
    running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    assert cleanup_row(running, family)['status'] == 'passed', running.journal()
    assert survivors(running) == []


def test_frozen_fake_contract_is_unchanged():
    digests = {key: hashlib.sha256(text.encode('utf-8')).hexdigest()
               for key, text in frozen_segments(FAKES / 'device_signals.py').items()}
    assert digests == FROZEN_FAKE_DIGESTS
