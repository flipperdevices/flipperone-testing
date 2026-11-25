#!/usr/bin/env python3
"""Exercise shipped profile tools on a disposable filesystem with a real stock root.

Run under ``unshare --mount --propagation private``. No synthetic kernel, initrd,
rootfs, profiles or update payloads stand in for the shipped artifacts.
"""
import json
import os
import re
import shutil
import signal
import sys
import uuid

import _profile_volume


def profile_lifecycle():
    with _profile_volume.volume() as (top, device, stock, root):
        name = '@QA-' + uuid.uuid4().hex
        renamed = name + '-renamed'
        with _profile_volume.step('Create a profile from the golden stock with create-profile'):
            _profile_volume.run('create-profile', '-d', device, '-y', '@stock-snapshots/' + stock, name)
            created = _profile_volume.info(top / name)
            boot_entries = _profile_volume.entries(top, name)
        marker = 'etc/qa-profile-sentinel'
        with _profile_volume.step('Write a marker file and save a restore point with create-snapshot'):
            (top / name / marker).write_text('before snapshot\n')
            _profile_volume.run('create-snapshot', '-d', device, '-p', name, 'qa-restore')
            snapshots = list((top / '@snapshots').glob(name + '_*'))
            if len(snapshots) != 1:
                raise RuntimeError('create-snapshot did not create exactly one owned restore point')
            snapshot = snapshots[0]
            saved = _profile_volume.info(snapshot)
        with _profile_volume.step('Rename the profile with rename-profile and read its boot entries'):
            _profile_volume.run('rename-profile', '-d', device, name, renamed)
            after_rename = _profile_volume.info(top / renamed)
            renamed_entries = _profile_volume.entries(top, renamed)
        with _profile_volume.step('Change the marker file, then restore the profile from the restore point'):
            (top / renamed / marker).write_text('after snapshot\n')
            _profile_volume.run('create-profile', '-d', device, '-y', '--no-keep', '@snapshots/' + snapshot.name, renamed)
            restored = _profile_volume.info(top / renamed)
            contents = (top / renamed / marker).read_text()
        with _profile_volume.step('Delete the profile and its restore point, then look for leftovers'):
            _profile_volume.run('delete-profile', '-d', device, '-y', renamed)
            _profile_volume.run('delete-snapshot', '-d', device, '-y', '@snapshots/' + snapshot.name)
            leftovers = [str(path.relative_to(top))
                         for parent in (top, top / '@snapshots', top / 'boot/loader/entries')
                         for path in parent.iterdir() if name.lstrip('@') in path.name]
        return {'created': created, 'saved': saved, 'renamed': after_rename, 'restored': restored,
                'restored_contents': contents, 'boot_entries': boot_entries,
                'renamed_entries': renamed_entries, 'leftovers': leftovers}


def older_published_build(device, profile, build, environment):
    """The newest build the product updater offers this profile below the target.

    The updater lists what its own artifact server publishes for the profile's kind,
    each with the channel it was built from. A pull-request build is not a release
    anyone updates from, so only the target's own channel counts.
    """
    listing = _profile_volume.run('update-profile', '-d', device, '--list', '--all', profile, timeout=120, env=environment)
    channels = {}
    for line in listing.splitlines():
        row = line.split()
        if len(row) >= 3 and row[0] == 'build' and row[1].isdigit():
            channels[row[1]] = row[2]
    if build not in channels:
        raise RuntimeError('The product updater does not list target build ' + build + ', so its channel is '
                           'unknown; set FO_TEST_LINUX_UPDATE_SOURCE_BUILD to a real older source build')
    older = [int(number) for number, channel in channels.items()
             if int(number) < int(build) and channel == channels[build]]
    if not older:
        raise RuntimeError('The product updater lists no build older than ' + build + ' on channel '
                           + channels[build] + '; set FO_TEST_LINUX_UPDATE_SOURCE_BUILD to a real older source build')
    return str(max(older))


def linux_update(build, source_build=None):
    if not isinstance(build, str) or not re.fullmatch(r'[0-9]+', build):
        raise RuntimeError('Set FO_TEST_LINUX_UPDATE_BUILD to the numeric real target rootfs build')
    if source_build is not None:
        if not isinstance(source_build, str) or not re.fullmatch(r'[0-9]+', source_build):
            raise RuntimeError('FO_TEST_LINUX_UPDATE_SOURCE_BUILD must select a numeric real source rootfs build')
        if int(source_build) >= int(build):
            raise RuntimeError('FO_TEST_LINUX_UPDATE_SOURCE_BUILD must be older than the selected target build')
    if not shutil.which('update-profile'):
        raise RuntimeError('The shipped update-profile command is missing')
    with _profile_volume.volume(image_gib=16, free_gib=20) as (top, device, stock, root):
        installed_stock = stock
        kind, old_build = stock[1:-len('_stock')].rsplit('_', 1)
        name = '@QA-' + uuid.uuid4().hex
        environment = dict(os.environ, FLIPPER_UPDATE_CACHE=str(root / 'cache'))
        with _profile_volume.step('Create a profile from the installed golden stock with create-profile'):
            _profile_volume.run('create-profile', '-d', device, '-y', '@stock-snapshots/' + stock, name)
        source_chosen = 'requested' if source_build is not None else None
        if source_build is None and int(build) <= int(old_build):
            # A candidate that was just installed is its own stock, so there is nothing
            # older on the drive to update from.
            with _profile_volume.step('Choose the newest published build older than ' + build + ' with update-profile --list --all'):
                source_build = older_published_build(device, name, build, environment)
                source_chosen = 'newest older build of the same channel'
        bootstrap = None
        if source_build is not None:
            with _profile_volume.step('Install older source build ' + source_build + ' with update-profile and verify its golden stock'):
                # The product updater supports --force for a real older build. Its
                # artifact download, digest verification, receive and migration stay
                # authoritative; no fabricated version or copied root stands in.
                _profile_volume.run('update-profile', '-d', device, '--force', source_build, name,
                    timeout=600, env=environment)
                source_stock = '@' + kind + '_' + source_build + '_stock'
                observed_origin = _profile_volume.origin(top / name)
                observed_build = _profile_volume.profile_build(top / name)
                stock_root = top / '@stock-snapshots' / source_stock
                source_info = _profile_volume.info(stock_root)
                stock_build = _profile_volume.profile_build(stock_root)
                if (observed_origin != source_stock or observed_build != source_build
                        or stock_build != source_build or 'readonly' not in source_info.get('Flags', '')):
                    raise RuntimeError('Bootstrap updater did not install the requested older source build '
                                       'and its read-only golden stock')
                bootstrap_entries = _profile_volume.entries(top, name)
            with _profile_volume.step('Recreate the profile from the pristine older stock'):
                # Start the measured upgrade from the pristine older stock, rather
                # than bootstrap migration leftovers. This also makes rollback UUID
                # assertions refer to the actual source of the measured transaction.
                _profile_volume.run('delete-profile', '-d', device, '-y', name)
                _profile_volume.run('create-profile', '-d', device, '-y', '@stock-snapshots/' + source_stock, name)
                if _profile_volume.origin(top / name) != source_stock or _profile_volume.profile_build(top / name) != source_build:
                    raise RuntimeError('Clean source profile does not match the bootstrapped older build')
            bootstrap = {'build': source_build, 'chosen': source_chosen, 'origin': observed_origin,
                         'observed_build': observed_build, 'stock_build': stock_build,
                         'stock': source_info, 'boot_entries': bootstrap_entries}
            stock, old_build = source_stock, source_build
        config_marker = 'etc/qa-update-sentinel'
        system_marker = 'usr/lib/qa-update-sentinel'
        with _profile_volume.step('Write a configuration marker and a system-file marker into the profile'):
            (top / name / config_marker).write_text('preserve configuration\n')
            (top / name / system_marker).write_text('discard forced system changes\n')
            before = _profile_volume.info(top / name)
        with _profile_volume.step('Update the profile to build ' + build + ' with update-profile --force'):
            _profile_volume.run('update-profile', '-d', device, '--force', build, name, timeout=600, env=environment)
        with _profile_volume.step('Read the updated profile: origin, build, both markers and boot entries'):
            after = _profile_volume.info(top / name)
            updated_origin = _profile_volume.origin(top / name)
            updated_build = _profile_volume.profile_build(top / name)
            target_stock = _profile_volume.info(top / '@stock-snapshots' / ('@' + kind + '_' + build + '_stock'))
            config = (top / name / config_marker).read_text()
            system_change_dropped = not (top / name / system_marker).exists()
            boot_entries = _profile_volume.entries(top, name)
        with _profile_volume.step('Roll the profile back with update-profile --rollback'):
            _profile_volume.run('update-profile', '-d', device, '--rollback', name)
        with _profile_volume.step('Read the rolled-back profile: origin, build, both markers and boot entries'):
            rollback = _profile_volume.info(top / name)
            rollback_origin = _profile_volume.origin(top / name)
            rollback_build = _profile_volume.profile_build(top / name)
            rollback_config = (top / name / config_marker).read_text()
            rollback_system = (top / name / system_marker).read_text()
            rollback_entries = _profile_volume.entries(top, name)
        return {'before': before, 'after': after, 'rollback': rollback,
                'old_origin': stock, 'expected_origin': '@' + kind + '_' + build + '_stock',
                'updated_origin': updated_origin, 'rollback_origin': rollback_origin,
                'updated_build': updated_build, 'expected_build': build,
                'rollback_build': rollback_build, 'old_build': old_build,
                'installed_origin': installed_stock, 'bootstrap': bootstrap,
                'target_stock': target_stock,
                'config': config, 'system_change_dropped': system_change_dropped,
                'rollback_config': rollback_config, 'rollback_system': rollback_system,
                'boot_entries': boot_entries, 'rollback_entries': rollback_entries}


def main():
    _profile_volume.JOURNAL.clear()
    stopping = []

    def terminate(signum, frame):
        # Only the first SIGTERM interrupts: a second one must not abort the cleanup the first started.
        if not stopping:
            stopping.append(signum)
            raise RuntimeError('Profile scenario interrupted; restoring owned mounts and loop device')

    # Caught, never ignored: an ignored SIGTERM would survive exec into the cleanup's children.
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        try:
            try:
                request = json.load(sys.stdin)
                if request['action'] == 'profile-lifecycle':
                    observation = profile_lifecycle()
                elif request['action'] == 'linux-update':
                    observation = linux_update(request.get('build'), request.get('source_build'))
                else:
                    raise ValueError('Unknown profile scenario')
            finally:
                # The scenario is over: no later signal may replace its reply.
                stopping.append('done')
            result = {'ok': True, 'observation': observation}
        except Exception as error:
            result = {'ok': False, 'error': str(error)}
        result['steps'] = _profile_volume.JOURNAL
        print(json.dumps(result))
        return 0 if result['ok'] else 1
    finally:
        # In-process callers keep their own handler.
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
