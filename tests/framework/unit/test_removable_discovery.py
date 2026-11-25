"""SD discovery must never select UFS, format media, or leak mounts."""
from pathlib import Path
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
