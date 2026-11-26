"""SPLIT-02: every split scenario file, started as a file, reaches its cleanup on one and on two SIGTERMs.

The frozen family pins start mediabox_service.py and profile_tools_lifecycle.py; these
tests start the other five product files and linux_update the same way: copied with
``_panel.py`` or ``_profile_volume.py`` into an empty directory and started through the
interpreter fake (site-packages and this checkout hidden, the script directory first on
sys.path, as ``python3 -B <file>`` has it on the DUT), then signalled at the point
tests/framework/fakes/device_signals.py stops them. Every fake records its pid and is
killed by pid in the teardown; the stalling panel is closed there too.
"""
import json
from pathlib import Path
import signal
import time

import pytest

from tests.framework.fakes.device_signals import FLIPCTL_HOME, SPLIT_SCENARIOS, start_split_scenario
from tests.framework.fakes.frozen.signal_tools import (FAMILY_EXIT_TIMEOUT, SETTLE_SECONDS, START_TIMEOUT, alive,
                                                       kill_recorded, wait_for_line)

# The journal row of apps_remove that deletes its fixture; the other four have no cleanup step.
FIXTURE_CLEANUP = 'Delete the remaining fixture files'
# Files added to that fixture, so its deletion lasts tens of milliseconds rather than one.
SLOW_FIXTURE_FILES = 5000


def guarded(request, running):
    """Register the teardown that kills every recorded fake and closes the panel before the test signals."""
    def stop():
        try:
            kill_recorded(running)
        finally:
            if running.listener is not None:
                running.listener.close()
    request.addfinalizer(stop)
    return running


def survivors(running):
    time.sleep(SETTLE_SECONDS)
    return [pid for pid in running.pids() if alive(pid)]


def fixture_paths(home):
    """The app fixture apps_remove creates in the service HOME: its folder, data and cache, each named qa-<hex>."""
    return [*home.glob('Apps/qa-*'), *home.glob('.local/share/flipctl/apps/qa-*'),
            *home.glob('.cache/flipctl/bundles/qa-*')]


@pytest.mark.parametrize('signals', [1, 2], ids=['one-sigterm', 'two-sigterms'])
@pytest.mark.parametrize('name', sorted(SPLIT_SCENARIOS))
def test_split_product_file_reaches_its_cleanup_on_sigterm(request, tmp_path, name, signals):
    running = guarded(request, start_split_scenario(tmp_path, name))
    assert running.process.poll() is None, running.output()
    home = running.root.path(FLIPCTL_HOME)
    if name == 'apps_remove':
        # Stalled at its first panel request, after it created the fixture.
        assert len(fixture_paths(home)) == 3, sorted(home.rglob('*'))
        if signals == 2:
            # The second signal has to land in the cleanup step, which takes about a millisecond: the
            # fixture folder gets files enough to make its deletion last, and the panel sends the signal
            # the moment the first one closed the connection, just before that step.
            folder, = home.glob('Apps/qa-*')
            for index in range(SLOW_FIXTURE_FILES):
                (folder / f'slow-{index}').write_bytes(b'')
            running.listener.on_close = lambda: running.process.send_signal(signal.SIGTERM)
    running.process.send_signal(signal.SIGTERM)
    if signals == 2 and name != 'apps_remove':
        # No cleanup step to wait for: the second signal follows at once.
        running.process.send_signal(signal.SIGTERM)
    if running.listener is not None:
        assert running.listener.finished.wait(START_TIMEOUT), running.output()
    code = running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    # One envelope line, an interruption, never a traceback.
    lines = [line for line in running.stdout_file.read_text().splitlines() if line.strip()]
    assert code == 1 and len(lines) == 1, running.output()
    assert 'Traceback' not in running.stderr_file.read_text(), running.output()
    reply = json.loads(lines[0])
    assert reply['status'] == 'failed' and reply['error_code'] == 'interrupted', reply
    if running.listener is not None:
        assert running.events()[-1:] == ['closed'], running.events()
    if name == 'apps_remove':
        assert [row['status'] for row in reply['steps'] if row['title'] == FIXTURE_CLEANUP] == ['passed'], reply
        assert fixture_paths(home) == [] and list(home.iterdir()) == [], sorted(home.rglob('*'))
    if name == 'apps_lifecycle':
        assert list(running.root.path('/var/tmp').glob('fone-app-manager-qa-*')) == []
    assert survivors(running) == []


# The events, new after the first SIGTERM, that show linux_update's cleanup is under way (as in the profile pin):
# the TERM-ignoring sender is being stopped, or the volume released.
VOLUME_CLEANUP_UNDER_WAY = ('term', 'umount', 'detach')


@pytest.mark.parametrize('signals', [1, 2], ids=['one-sigterm', 'two-sigterms'])
def test_linux_update_releases_its_volume_on_sigterm(request, tmp_path, signals):
    running = guarded(request, start_split_scenario(tmp_path, 'linux_update'))
    # Blocked in volume() at the TERM-ignoring btrfs send and its receiver, with the loop device attached.
    assert running.process.poll() is None, running.output()
    before = len(running.events())
    running.process.send_signal(signal.SIGTERM)
    if signals == 2:
        # RuntimeError at once if the file exits before its cleanup is under way.
        wait_for_line(running.events_file, VOLUME_CLEANUP_UNDER_WAY, START_TIMEOUT, running.process, after=before)
        running.process.send_signal(signal.SIGTERM)
    code = running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    lines = [line for line in running.stdout_file.read_text().splitlines() if line.strip()]
    assert code == 1 and len(lines) == 1, running.output()
    assert 'Traceback' not in running.stderr_file.read_text(), running.output()
    reply = json.loads(lines[0])
    assert reply['status'] == 'failed' and reply['error_code'] == 'interrupted', reply
    assert running.cleanup_outcome() == 'passed', reply
    events = running.events()[before:]
    # The sender ignored its SIGTERM and is gone all the same: stop_process reached its SIGKILL.
    assert 'term' in events and 'detach' in events and 'umount' in events, events
    # The disposable image lived in the fake root, and nothing of it is left there.
    image = Path((running.work / 'loop-image').read_text())
    assert image.resolve().is_relative_to(running.root.root), image
    assert list(running.root.path('/var/tmp').iterdir()) == []
    assert survivors(running) == []


def test_a_sigterm_during_a_tool_call_stops_that_tool_and_releases_the_volume(request, tmp_path):
    running = guarded(request, start_split_scenario(tmp_path, 'profile_tools_lifecycle'))
    # Blocked in _profile_volume.run at a TERM-ignoring create-profile in its own session, which the
    # outer timeout's process-group SIGTERM would not reach on the DUT.
    assert running.process.poll() is None, running.output()
    tool = int((running.work / 'stalled.pid').read_text())
    before = len(running.events())
    running.process.send_signal(signal.SIGTERM)
    code = running.process.wait(timeout=FAMILY_EXIT_TIMEOUT)
    lines = [line for line in running.stdout_file.read_text().splitlines() if line.strip()]
    assert code == 1 and len(lines) == 1, running.output()
    reply = json.loads(lines[0])
    assert reply['status'] == 'failed' and reply['error_code'] == 'interrupted', reply
    assert running.cleanup_outcome() == 'passed', reply
    events = running.events()[before:]
    # run() stopped its tool before the release: the tool ignored its SIGTERM and is gone all the same.
    assert events[:1] == ['term'] and 'umount' in events and 'detach' in events, events
    assert events.index('term') < events.index('umount'), events
    time.sleep(SETTLE_SECONDS)
    assert not alive(tool)
    assert list(running.root.path('/var/tmp').iterdir()) == []
    assert survivors(running) == []
