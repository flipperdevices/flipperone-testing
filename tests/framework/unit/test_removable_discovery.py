"""SD discovery must never select UFS, format media, or leak mounts."""
from pathlib import Path
import signal
import threading
import time
from unittest.mock import Mock

import pytest

from tests.framework.fakes import scenario_loader

# The storage stage and the stage services it reads SYS and run_command from, loaded the DUT way.
storage = scenario_loader.load('storage')
watchdog = scenario_loader.load('_watchdog')


def discovery(monkeypatch, tmp_path, disks):
    sysfs = tmp_path / 'sys'
    kind = sysfs / 'class/block/mmcblk0/device/type'
    kind.parent.mkdir(parents=True)
    kind.write_text('SD\n')
    monkeypatch.setattr(watchdog, 'SYS', sysfs)
    monkeypatch.setattr(storage, 'command_json', lambda *args: {'blockdevices': disks})
    commands = Mock()
    monkeypatch.setattr(watchdog, 'run_command', commands)
    monkeypatch.setattr(storage.os, 'readlink', lambda path: 'private' if '/self/' in path else 'global')
    return commands


def sd(mounts=None):
    return {'name': '/dev/mmcblk0', 'type': 'disk', 'children': [
        {'name': '/dev/mmcblk0p1', 'type': 'part', 'fstype': 'vfat', 'mountpoints': mounts or []}]}


@pytest.mark.parametrize('disks', [[], [{'name': '/dev/sda', 'type': 'disk', 'fstype': 'btrfs'}]])
def test_missing_sd_cannot_fall_back_to_ufs(monkeypatch, tmp_path, disks):
    commands = discovery(monkeypatch, tmp_path, disks)
    with pytest.raises(watchdog.StageFailure, match='No SD card') as error:
        with storage.removable_storage_root(None, tmp_path):
            pytest.fail('No SD filesystem was selected')
    assert error.value.status == 'missing_removable'
    commands.assert_not_called()


def test_present_card_without_a_supported_filesystem_is_a_failure(monkeypatch, tmp_path):
    disk = sd()
    disk['children'][0]['fstype'] = None
    commands = discovery(monkeypatch, tmp_path, [disk])
    with pytest.raises(watchdog.StageFailure, match='found 0') as error:
        with storage.removable_storage_root(None, tmp_path):
            pass
    assert error.value.status == 'error'
    commands.assert_not_called()


def test_ambiguous_sd_partitions_require_an_explicit_selection(monkeypatch, tmp_path):
    disk = sd()
    disk['children'].append({'name': '/dev/mmcblk0p2', 'fstype': 'ext4'})
    commands = discovery(monkeypatch, tmp_path, [disk])
    with pytest.raises(watchdog.StageFailure, match='found 2'):
        with storage.removable_storage_root(None, tmp_path):
            pass
    commands.assert_not_called()


def test_mounted_sd_is_reused_without_remounting(monkeypatch, tmp_path):
    commands = discovery(monkeypatch, tmp_path, [sd(['/media/card'])])
    with storage.removable_storage_root(None, tmp_path) as root:
        assert root == Path('/media/card')
    commands.assert_not_called()


def test_automatic_sd_mount_is_cleaned_after_a_failed_crc(monkeypatch, tmp_path):
    commands = discovery(monkeypatch, tmp_path, [sd()])
    with pytest.raises(RuntimeError, match='synthetic CRC failure'):
        with storage.removable_storage_root(None, tmp_path) as root:
            assert root.is_dir()
            raise RuntimeError('synthetic CRC failure')
    assert not root.exists()
    mount, unmount = [call.args[0] for call in commands.call_args_list]
    assert mount[:4] == ['mount', '-o', 'rw,nosuid,nodev,noexec', '--']
    assert mount[4] == '/dev/mmcblk0p1'
    assert unmount == ['umount', '--', str(root)]


# Fake mount and umount on PATH, so the automount branch runs its real commands without root on
# macOS and Linux. The fake mount puts a card file into the mountpoint as a mounted card shows its
# files there; the fake umount takes it away again, as a real unmount does. A cleanup that
# removes the mountpoint recursively while the card is "mounted" deletes that file.
CARD_FILE = 'card-photo.jpg'
MOUNT = """#!/bin/sh
target="$5"
echo kept > "$target/{card}"
echo "mount $target" >> "{events}"
{after}
"""
UMOUNT = """#!/bin/sh
echo "umount $*" >> "{events}"
{after}
"""


@pytest.fixture
def stop_cleared():
    """STOP is module state of the shared _watchdog module: no test may leave it set."""
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()
    yield
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()


def card_tools(monkeypatch, tmp_path, *, umount_fails=False, mount_waits=False, umount_keeps_files=False):
    """Discovery of one unmounted SD filesystem with the fake mount and umount first on PATH; the events file.

    run_command stays the real one, so both commands run in their own groups under their bounds.
    ``umount_keeps_files``: umount exits 0 and the card's file stays, as when a second mount is
    stacked on the target or a wrapper umount reports success.
    """
    kind = tmp_path / 'sys/class/block/mmcblk0/device/type'
    kind.parent.mkdir(parents=True)
    kind.write_text('SD\n')
    monkeypatch.setattr(watchdog, 'SYS', tmp_path / 'sys')
    monkeypatch.setattr(storage, 'command_json', lambda *args: {'blockdevices': [sd()]})
    monkeypatch.setattr(storage.os, 'readlink', lambda path: 'private' if '/self/' in path else 'global')
    # Mountpoints are created under tmp_path, so a mountpoint a test leaves in place is removed with it.
    temporary = tmp_path / 'tmp'
    temporary.mkdir()
    monkeypatch.setattr(storage.tempfile, 'tempdir', str(temporary))
    tools = tmp_path / 'bin'
    tools.mkdir()
    events = tmp_path / 'events.txt'
    # The sleep is the script's child, so a survivor still names this tmp_path in its parent's argv.
    after = 'exit 1' if umount_fails else 'exit 0' if umount_keeps_files else f'rm -f -- "$2/{CARD_FILE}"'
    scripts = {'mount': MOUNT.format(card=CARD_FILE, events=events, after='sleep 30' if mount_waits else ''),
               'umount': UMOUNT.format(events=events, after=after)}
    for name, text in scripts.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    monkeypatch.setenv('PATH', f"{tools}:{watchdog.os.environ['PATH']}")
    (tmp_path / 'results').mkdir()
    return events


def mountpoints(tmp_path):
    return sorted((tmp_path / 'tmp').glob('fone-nightly-sd-*'))


def interrupt():
    watchdog.STOP_SIGNALS.append(signal.SIGTERM)
    watchdog.STOP.set()


def test_interrupted_automatic_mount_is_unmounted_before_its_mountpoint_is_removed(monkeypatch, tmp_path,
                                                                                    stop_cleared):
    events = card_tools(monkeypatch, tmp_path)
    output = tmp_path / 'results'
    with pytest.raises(watchdog.StageFailure) as error:
        with storage.removable_storage_root(None, output) as root:
            assert (root / CARD_FILE).is_file()
            # A SIGTERM while fio runs: run_command raises interrupted out of the body.
            interrupt()
            watchdog.check_stop()
    assert error.value.status == 'interrupted'
    assert events.read_text().splitlines() == [f'mount {root}', f'umount -- {root}']
    assert (output / 'storage-removable-unmount.log').is_file()
    assert not root.exists() and mountpoints(tmp_path) == []


def test_a_failed_umount_leaves_the_mountpoint_and_the_card_files(monkeypatch, tmp_path, stop_cleared):
    events = card_tools(monkeypatch, tmp_path, umount_fails=True)
    with pytest.raises(watchdog.StageFailure) as error:
        with storage.removable_storage_root(None, tmp_path / 'results') as root:
            interrupt()
            watchdog.check_stop()
    assert events.read_text().splitlines() == [f'mount {root}', f'umount -- {root}']
    # The card's files are still there: nothing removed the still-mounted tree.
    assert (root / CARD_FILE).read_text() == 'kept\n'
    assert error.value.status == 'error'
    assert str(root) in str(error.value)
    assert isinstance(error.value.__cause__, watchdog.StageFailure)


def test_a_mountpoint_that_is_not_empty_after_a_passed_umount_is_never_removed_recursively(monkeypatch, tmp_path,
                                                                                         stop_cleared):
    # The umount exits 0, yet the card's file is still under the mountpoint: only rmdir may remove
    # it, and rmdir refuses a directory that is not empty, so the stage fails and the file stays.
    events = card_tools(monkeypatch, tmp_path, umount_keeps_files=True)
    with pytest.raises((OSError, watchdog.StageFailure)) as error:
        with storage.removable_storage_root(None, tmp_path / 'results') as root:
            pass
    assert events.read_text().splitlines() == [f'mount {root}', f'umount -- {root}']
    assert (root / CARD_FILE).read_text() == 'kept\n'
    # run_stage turns either exception into the stage's error naming the mountpoint.
    assert getattr(error.value, 'status', 'error') == 'error'
    assert str(root) in str(error.value)


@pytest.mark.parametrize('umount_fails', [False, True], ids=['umount-passes', 'umount-fails'])
def test_a_stop_during_mount_still_unmounts_before_removing_the_mountpoint(monkeypatch, tmp_path, stop_cleared,
                                                                          umount_fails):
    events = card_tools(monkeypatch, tmp_path, umount_fails=umount_fails, mount_waits=True)

    def stop_once_mounted():
        # The mount syscall completed (the card file is there), mount itself has not returned.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not events.exists():
            time.sleep(0.01)
        interrupt()

    thread = threading.Thread(target=stop_once_mounted)
    thread.start()
    try:
        with pytest.raises(watchdog.StageFailure) as error:
            with storage.removable_storage_root(None, tmp_path / 'results'):
                pytest.fail('An interrupted mount must not yield its mountpoint')
    finally:
        thread.join(timeout=15)
    assert error.value.status == 'interrupted'
    root = Path(events.read_text().splitlines()[0].split(' ', 1)[1])
    assert events.read_text().splitlines() == [f'mount {root}', f'umount -- {root}']
    if umount_fails:
        assert (root / CARD_FILE).read_text() == 'kept\n'
        assert str(root) in str(error.value)
    else:
        assert not root.exists() and mountpoints(tmp_path) == []


def test_auto_mount_cannot_change_the_global_namespace(monkeypatch, tmp_path):
    commands = discovery(monkeypatch, tmp_path, [sd()])
    monkeypatch.setattr(storage.os, 'readlink', lambda path: 'global')
    with pytest.raises(watchdog.StageFailure, match='private mount namespace'):
        with storage.removable_storage_root(None, tmp_path):
            pass
    commands.assert_not_called()


def test_sd_used_as_running_root_is_not_a_scratch_mount(monkeypatch, tmp_path):
    commands = discovery(monkeypatch, tmp_path, [sd(['/'])])
    with pytest.raises(watchdog.StageFailure, match='running root filesystem'):
        with storage.removable_storage_root(None, tmp_path):
            pass
    commands.assert_not_called()
