#!/usr/bin/env python3
"""Exercise shipped profile tools on a disposable filesystem with a real stock root.

Run under ``unshare --mount --propagation private``. No synthetic kernel, initrd,
rootfs, profiles or update payloads stand in for the shipped artifacts.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid


# Actions of the running scenario, returned to the host as its report steps.
JOURNAL = []


@contextmanager
def step(title):
    """Record one action and its outcome; the scenario's control flow is unchanged."""
    row = {'title': title, 'status': 'passed'}
    JOURNAL.append(row)
    began = time.monotonic()
    try:
        yield
    except BaseException as error:
        row['status'] = 'failed'
        row['error'] = (type(error).__name__ + ': ' + str(error))[:300]
        raise
    finally:
        row['seconds'] = round(time.monotonic() - began, 3)


def run(*argv, timeout=120, env=None):
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException:
        stop_process(process)
        raise
    if process.returncode:
        raise RuntimeError(f'{argv[0]} failed ({process.returncode}): {stdout[-3000:]} {stderr[-3000:]}')
    return stdout.strip()


def stop_process(process):
    """Stop tool descendants before releasing the filesystem they can still mutate."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    # The parent shell can exit before a child; kill the complete owned group.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


def info(path):
    fields = {}
    for line in run('btrfs', 'subvolume', 'show', str(path)).splitlines():
        if ':' in line:
            key, value = line.strip().split(':', 1)
            fields[key] = value.strip()
    return fields


def origin(path):
    lines = (path / 'etc/profile_origin').read_text().splitlines()
    names = [line.split('=', 1)[1] for line in lines if line.startswith('origin_stock_name=')]
    if len(names) != 1 or not re.fullmatch(r'@[A-Za-z0-9_-]+_[0-9]+_stock', names[0]):
        raise RuntimeError('Real installed profile has no unambiguous numeric stock origin')
    return names[0]


def profile_build(root):
    """Read os-release with symlinks resolved inside this profile, as after boot."""
    pending, resolved, links = ['etc', 'os-release'], [], 0
    while pending:
        part = pending.pop(0)
        if part in ('', '.', '/'):
            continue
        if part == '..':
            resolved = resolved[:-1]
            continue
        path = root.joinpath(*resolved, part)
        if path.is_symlink():
            links += 1
            if links > 40:
                raise RuntimeError('Profile os-release symlink loop')
            target = Path(os.readlink(path))
            if target.is_absolute():
                resolved = []
            pending = list(target.parts) + pending
        else:
            resolved.append(part)
    builds = []
    for line in root.joinpath(*resolved).read_text().splitlines():
        key, separator, value = line.partition('=')
        if separator and key == 'BUILD_ID':
            builds.extend(shlex.split(value))
    if len(builds) != 1:
        raise RuntimeError('Profile os-release has no unambiguous BUILD_ID')
    return builds[0]


def mounted(path):
    # Source/target paths contain no whitespace. Inspect actual kernel state even
    # if mount completed just before a command timeout lost its acknowledgement.
    return any(line.split()[4] == str(path) for line in Path('/proc/self/mountinfo').read_text().splitlines())


def entries(top, profile):
    result = []
    for path in (top / 'boot/loader/entries').glob('*.conf'):
        values = {}
        for line in path.read_text().splitlines():
            key, _, value = line.partition(' ')
            values.setdefault(key, []).append(value.strip())
        options = shlex.split(' '.join(values.get('options', [])))
        if not any(argument.startswith('rootflags=') and 'subvol=' + profile in argument.split('=', 1)[1].split(',')
                   for argument in options):
            continue
        # Entries contain paths from the top-level Btrfs root, as U-Boot reads it.
        for key in ('linux', 'initrd'):
            if key not in values:
                raise RuntimeError('Profile boot entry has no ' + key)
            for target in values[key]:
                candidate = (top / target.lstrip('/')).resolve()
                if not candidate.is_relative_to(top.resolve()) or not candidate.is_file() or not candidate.stat().st_size:
                    raise RuntimeError('Profile boot entry has a missing/empty/outside ' + key)
        result.append(path.name)
    if not result:
        raise RuntimeError('No complete boot entry targets ' + profile)
    return result


@contextmanager
def volume(*, image_gib=8, free_gib=4):
    """Copy only a genuine readonly golden root into an owned sparse image."""
    with step('Verify the shipped profile tools and the installed Btrfs product root'):
        for tool in ('btrfs', 'mkfs.btrfs', 'losetup', 'mount', 'umount', 'create-profile',
                     'create-snapshot', 'rename-profile', 'delete-profile', 'delete-snapshot'):
            if not shutil.which(tool):
                raise RuntimeError('Required shipped profile/scenario tool is missing: ' + tool)
        baseline = origin(Path('/'))
        filesystem = run('findmnt', '-n', '-o', 'FSTYPE', '/')
        if filesystem != 'btrfs':
            raise RuntimeError('Profile scenarios require a real installed Btrfs product root')
        fsuuid = run('findmnt', '-n', '-o', 'UUID', '/')
        if not re.fullmatch(r'[0-9a-fA-F-]{36}', fsuuid):
            raise RuntimeError('Cannot identify the mounted product filesystem UUID')
    directory = tempfile.mkdtemp(prefix='fone-profile-qa-', dir='/var/tmp')
    cleanup_complete = False
    try:
        root = Path(directory)
        source, top = root / 'source', root / 'target'
        source.mkdir()
        top.mkdir()
        image = root / 'target.btrfs'
        loop = None
        source_mounted = target_mounted = False
        try:
            with step('Create a disposable Btrfs filesystem on an owned loop device'):
                run('mount', '-t', 'btrfs', '-o', 'ro,subvolid=5', 'UUID=' + fsuuid, str(source))
                source_mounted = True
                stock = source / '@stock-snapshots' / baseline
                if 'readonly' not in info(stock).get('Flags', ''):
                    raise RuntimeError('Installed origin stock is not read-only')
                # Sparse image capacity is not a promise of physical host storage.
                if shutil.disk_usage(root).free < free_gib * 1024**3:
                    raise RuntimeError(f'Profile scenario needs at least {free_gib} GiB free scratch storage')
                with image.open('wb') as output:
                    output.truncate(image_gib * 1024**3)
                selected = run('losetup', '--find', '--show', str(image))
                if not re.fullmatch(r'/dev/loop[0-9]+', selected):
                    raise RuntimeError('losetup returned an unexpected owned device')
                loop = selected
                backing = run('losetup', '--noheadings', '--output', 'BACK-FILE', loop)
                if Path(backing).resolve() != image.resolve():
                    raise RuntimeError('Owned loop device does not reference the disposable image')
                run('mkfs.btrfs', '-f', loop)
                run('mount', '-t', 'btrfs', loop, str(top))
                target_mounted = True
                for name in ('@snapshots', '@stock-snapshots', 'boot'):
                    run('btrfs', 'subvolume', 'create', str(top / name))
            with step('Copy the installed read-only golden stock into the disposable filesystem'):
                with tempfile.TemporaryFile() as errors:
                    sender = subprocess.Popen(['btrfs', 'send', str(stock)], stdout=subprocess.PIPE,
                                              stderr=errors, start_new_session=True)
                    receiver = None
                    try:
                        receiver = subprocess.Popen(['btrfs', 'receive', str(top / '@stock-snapshots')],
                                                    stdin=sender.stdout, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, start_new_session=True)
                        sender.stdout.close()
                        receiver.communicate(timeout=240)
                        send_code = sender.wait(timeout=15)
                        if receiver.returncode or send_code:
                            raise RuntimeError('Could not seed the scenario with the real installed golden stock')
                    finally:
                        if receiver is not None and receiver.poll() is None:
                            stop_process(receiver)
                        if sender.poll() is None:
                            stop_process(sender)
            yield top, loop, baseline, root
        finally:
            with step('Unmount the disposable filesystem and detach its loop device'):
                # A detached loop/failed unmount is a failed scenario, never a silent leak.
                errors = []
                if target_mounted or mounted(top):
                    try:
                        run('umount', str(top), timeout=20)
                    except Exception as error:
                        errors.append(str(error))
                try:
                    # Allocation may have completed before its stdout was lost to an
                    # interrupt. Discover by the uniquely owned backing image too.
                    associated = (json.loads(run('losetup', '--json', '--list', '--associated', str(image),
                                                 '--output', 'NAME,BACK-FILE', timeout=10))
                                  if image.exists() else {'loopdevices': []})
                    devices = {loop} if loop else set()
                    for device in associated.get('loopdevices', []):
                        if (re.fullmatch(r'/dev/loop[0-9]+', str(device.get('name')))
                                and Path(device.get('back-file', '')).resolve() == image.resolve()):
                            devices.add(device['name'])
                    for device in devices:
                        run('losetup', '--detach', device, timeout=10)
                except Exception as error:
                    errors.append(str(error))
                if source_mounted or mounted(source):
                    try:
                        run('umount', str(source), timeout=20)
                    except Exception as error:
                        errors.append(str(error))
                if errors:
                    raise RuntimeError('Disposable profile filesystem cleanup failed: ' + '; '.join(errors))
                cleanup_complete = True
    finally:
        # Never recursively remove a path whose unmount failed. Namespace exit
        # releases its mounts; leave scratch bytes available for explicit recovery.
        if cleanup_complete:
            shutil.rmtree(directory)


def profile_lifecycle():
    with volume() as (top, device, stock, root):
        name = '@QA-' + uuid.uuid4().hex
        renamed = name + '-renamed'
        with step('Create a profile from the golden stock with create-profile'):
            run('create-profile', '-d', device, '-y', '@stock-snapshots/' + stock, name)
            created = info(top / name)
            boot_entries = entries(top, name)
        marker = 'etc/qa-profile-sentinel'
        with step('Write a marker file and save a restore point with create-snapshot'):
            (top / name / marker).write_text('before snapshot\n')
            run('create-snapshot', '-d', device, '-p', name, 'qa-restore')
            snapshots = list((top / '@snapshots').glob(name + '_*'))
            if len(snapshots) != 1:
                raise RuntimeError('create-snapshot did not create exactly one owned restore point')
            snapshot = snapshots[0]
            saved = info(snapshot)
        with step('Rename the profile with rename-profile and read its boot entries'):
            run('rename-profile', '-d', device, name, renamed)
            after_rename = info(top / renamed)
            renamed_entries = entries(top, renamed)
        with step('Change the marker file, then restore the profile from the restore point'):
            (top / renamed / marker).write_text('after snapshot\n')
            run('create-profile', '-d', device, '-y', '--no-keep', '@snapshots/' + snapshot.name, renamed)
            restored = info(top / renamed)
            contents = (top / renamed / marker).read_text()
        with step('Delete the profile and its restore point, then look for leftovers'):
            run('delete-profile', '-d', device, '-y', renamed)
            run('delete-snapshot', '-d', device, '-y', '@snapshots/' + snapshot.name)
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
    listing = run('update-profile', '-d', device, '--list', '--all', profile, timeout=120, env=environment)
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
    with volume(image_gib=16, free_gib=20) as (top, device, stock, root):
        installed_stock = stock
        kind, old_build = stock[1:-len('_stock')].rsplit('_', 1)
        name = '@QA-' + uuid.uuid4().hex
        environment = dict(os.environ, FLIPPER_UPDATE_CACHE=str(root / 'cache'))
        with step('Create a profile from the installed golden stock with create-profile'):
            run('create-profile', '-d', device, '-y', '@stock-snapshots/' + stock, name)
        source_chosen = 'requested' if source_build is not None else None
        if source_build is None and int(build) <= int(old_build):
            # A candidate that was just installed is its own stock, so there is nothing
            # older on the drive to update from.
            with step('Choose the newest published build older than ' + build + ' with update-profile --list --all'):
                source_build = older_published_build(device, name, build, environment)
                source_chosen = 'newest older build of the same channel'
        bootstrap = None
        if source_build is not None:
            with step('Install older source build ' + source_build + ' with update-profile and verify its golden stock'):
                # The product updater supports --force for a real older build. Its
                # artifact download, digest verification, receive and migration stay
                # authoritative; no fabricated version or copied root stands in.
                run('update-profile', '-d', device, '--force', source_build, name,
                    timeout=600, env=environment)
                source_stock = '@' + kind + '_' + source_build + '_stock'
                observed_origin = origin(top / name)
                observed_build = profile_build(top / name)
                stock_root = top / '@stock-snapshots' / source_stock
                source_info = info(stock_root)
                stock_build = profile_build(stock_root)
                if (observed_origin != source_stock or observed_build != source_build
                        or stock_build != source_build or 'readonly' not in source_info.get('Flags', '')):
                    raise RuntimeError('Bootstrap updater did not install the requested older source build '
                                       'and its read-only golden stock')
                bootstrap_entries = entries(top, name)
            with step('Recreate the profile from the pristine older stock'):
                # Start the measured upgrade from the pristine older stock, rather
                # than bootstrap migration leftovers. This also makes rollback UUID
                # assertions refer to the actual source of the measured transaction.
                run('delete-profile', '-d', device, '-y', name)
                run('create-profile', '-d', device, '-y', '@stock-snapshots/' + source_stock, name)
                if origin(top / name) != source_stock or profile_build(top / name) != source_build:
                    raise RuntimeError('Clean source profile does not match the bootstrapped older build')
            bootstrap = {'build': source_build, 'chosen': source_chosen, 'origin': observed_origin,
                         'observed_build': observed_build, 'stock_build': stock_build,
                         'stock': source_info, 'boot_entries': bootstrap_entries}
            stock, old_build = source_stock, source_build
        config_marker = 'etc/qa-update-sentinel'
        system_marker = 'usr/lib/qa-update-sentinel'
        with step('Write a configuration marker and a system-file marker into the profile'):
            (top / name / config_marker).write_text('preserve configuration\n')
            (top / name / system_marker).write_text('discard forced system changes\n')
            before = info(top / name)
        with step('Update the profile to build ' + build + ' with update-profile --force'):
            run('update-profile', '-d', device, '--force', build, name, timeout=600, env=environment)
        with step('Read the updated profile: origin, build, both markers and boot entries'):
            after = info(top / name)
            updated_origin = origin(top / name)
            updated_build = profile_build(top / name)
            target_stock = info(top / '@stock-snapshots' / ('@' + kind + '_' + build + '_stock'))
            config = (top / name / config_marker).read_text()
            system_change_dropped = not (top / name / system_marker).exists()
            boot_entries = entries(top, name)
        with step('Roll the profile back with update-profile --rollback'):
            run('update-profile', '-d', device, '--rollback', name)
        with step('Read the rolled-back profile: origin, build, both markers and boot entries'):
            rollback = info(top / name)
            rollback_origin = origin(top / name)
            rollback_build = profile_build(top / name)
            rollback_config = (top / name / config_marker).read_text()
            rollback_system = (top / name / system_marker).read_text()
            rollback_entries = entries(top, name)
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
    JOURNAL.clear()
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
        result['steps'] = JOURNAL
        print(json.dumps(result))
        return 0 if result['ok'] else 1
    finally:
        # In-process callers keep their own handler.
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
