#!/usr/bin/env python3
"""The profile scenarios' shared code: journal, tool runner, disposable Btrfs volume and reply (stdlib only).

Delivered beside every profile scenario and user-update, never started itself. A scenario
reaches it only as ``_profile_volume.<name>``, so there is one module object and one patch target.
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


class Interrupted(RuntimeError):
    """The first SIGTERM; a RuntimeError, so the scenario's own except and finally blocks still clean up."""


class Refused(ValueError):
    """A start serve does not run: its argv or request is wrong, and nothing on the DUT has changed."""


def read_request(argv, keys):
    """The request on stdin for the argv ``['run']``: one JSON object whose keys are all in ``keys``."""
    if argv != ['run']:
        raise Refused('Expected the single argument run')
    try:
        request = json.load(sys.stdin)
    except ValueError:
        request = None
    if not isinstance(request, dict):
        raise Refused('The request is not one JSON object')
    unknown = sorted(set(request) - set(keys))
    if unknown:
        raise Refused('Unknown request keys: ' + ', '.join(unknown))
    return request


def serve(argv, body, keys):
    """Run ``body(request)`` and print its reply envelope as the last line; the exit code 0, 1 or 2.

    A refused start (exit 2) runs nothing; an interrupted one carries ``error_code: interrupted``.
    """
    JOURNAL.clear()
    stopping = []

    def terminate(signum, frame):
        # Only the first SIGTERM interrupts: a second one must not abort the cleanup the first started.
        if not stopping:
            stopping.append(signum)
            raise Interrupted('Profile scenario interrupted; restoring owned mounts and loop device')

    # Caught, never ignored: an ignored SIGTERM would survive exec into the cleanup's children.
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        reply = {'status': 'failed', 'value': None, 'error': None, 'diagnostics': {}, 'steps': JOURNAL}
        try:
            try:
                value = body(read_request(argv, keys))
            finally:
                # The scenario is over: no later signal may replace its reply.
                stopping.append('done')
            reply.update(status='passed', value=value)
            code = 0
        except Refused as error:
            reply.update(error=str(error), error_code='refused')
            code = 2
        except Exception as error:
            # The envelope needs a non-empty error text.
            reply.update(error=str(error) or type(error).__name__)
            if isinstance(error, Interrupted):
                reply['error_code'] = 'interrupted'
            code = 1
        # Flushed while the handler above still holds a late SIGTERM: the reply line is out before it is restored.
        print(json.dumps(reply), flush=True)
        return code
    finally:
        # In-process callers keep their own handler.
        signal.signal(signal.SIGTERM, previous)
