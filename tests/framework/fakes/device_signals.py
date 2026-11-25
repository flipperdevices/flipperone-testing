"""Device files started as files on this machine and signalled while their load or cleanup runs.

Everything here is adapter code: where today's device files live and how they are
started. Each block starts with ``# adapter: may change in Phases 4-7``. The signal
fakes and the helpers that observe them are frozen contract in
tests/framework/fakes/frozen/signal_tools.py.

Every fake tool is written into a directory named ``fone-pin-fake-bin`` and every
process it forks carries ``fone-pin-fake`` in its argv, so ``pgrep -f fone-pin-fake``
finds any survivor whatever argv the device code passes. Each tool (and the child it
forks) appends its own pid to ``<work>/pids.txt`` and its event words to
``<work>/events.txt``. No device, root or network is needed, on macOS or Linux.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

from fone_testing.platforms.linux.tools import StressNg
from fone_testing.platforms.linux.workloads import command_plan
from tests.framework.fakes.device_root import FakeRoot, device_closure, write_interpreter
from tests.framework.fakes.frozen.signal_tools import START_TIMEOUT, kill_recorded, wait_for_line, write_signal_tools


# adapter: may change in Phases 4-7
# The journal step of each family scenario that undoes what the scenario changed.
CLEANUP_STEPS = {'product': 'Start kodi.service again and observe Kodi running',
                 'profile': 'Unmount the disposable filesystem and detach its loop device'}


# adapter: may change in Phases 4-7
class Running:
    """A device file started as a file, its fake tools and what they recorded."""

    def __init__(self, process, work, root, document=None, family=None):
        self.process = process
        self.work = Path(work)
        self.root = root
        self.document = document
        self.family = family
        self.events_file = self.work / 'events.txt'
        self.stdout_file = self.work / 'stdout.txt'
        self.stderr_file = self.work / 'stderr.txt'

    def pids(self):
        path = self.work / 'pids.txt'
        return [int(line) for line in path.read_text().split()] if path.exists() else []

    def events(self):
        return self.events_file.read_text().splitlines() if self.events_file.exists() else []

    def output(self):
        """stdout and stderr of the started file, for assertion messages."""
        return '\n'.join(path.read_text() for path in (self.stdout_file, self.stderr_file) if path.exists())

    def reply(self):
        assert self.process.poll() is not None, 'the started file is still running'
        lines = [line for line in self.stdout_file.read_text().splitlines() if line.strip()]
        assert lines, self.output()
        return json.loads(lines[-1])

    def journal(self):
        return self.reply()['steps']

    def failed(self):
        """The finished family file reported its scenario as failed."""
        # The product scenarios reply with the envelope; the profile family still with ``ok``.
        if self.family == 'product':
            return self.reply()['status'] == 'failed'
        return self.reply()['ok'] is False

    def cleanup_outcome(self):
        """'passed' or 'failed' for the family's cleanup step, None if the journal has none."""
        rows = [row for row in self.journal() if row['title'] == CLEANUP_STEPS[self.family]]
        if len(rows) > 1:
            raise RuntimeError(f'the cleanup step appears {len(rows)} times: {self.journal()}')
        return rows[0]['status'] if rows else None


# adapter: may change in Phases 4-7
def _start(work, root, interpreter, tools, name, argv, *, stdin=None, document=None, ready=(), family=None):
    """Copy device file ``name`` with its closure into an empty directory and start it there through the interpreter fake."""
    alone = work / 'alone'
    alone.mkdir()
    copy = alone / argv[0]
    main, *siblings = device_closure(name)
    shutil.copyfile(main, copy)
    for sibling in siblings:
        shutil.copyfile(sibling, alone / sibling.name)
    env = {'PATH': os.pathsep.join([str(tools), str(interpreter), os.environ.get('PATH', os.defpath)])}
    with open(work / 'stdout.txt', 'wb') as stdout, open(work / 'stderr.txt', 'wb') as stderr:
        process = subprocess.Popen([str(interpreter / 'python3'), str(copy), *argv[1:]], cwd=alone, env=env,
                                   stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, start_new_session=True)
    running = Running(process, work, root, document, family)
    try:
        if stdin is not None:
            process.stdin.write(stdin)
            process.stdin.close()
        for word in ready:
            try:
                wait_for_line(running.events_file, word, START_TIMEOUT, process)
            except (RuntimeError, TimeoutError) as error:
                # A start error, never an AssertionError a pin could take for its expected failure.
                raise RuntimeError(str(error) + '\n' + running.output()) from None
    except BaseException:
        kill_recorded(running)
        raise
    return running


# adapter: may change in Phases 4-7
def start_runner_load(work):
    """The launcher closure as files, running the host-built cpu plan with a TERM-ignoring load and grandchild.

    The plan carries ``results`` as its output, so the stage file is still ``results/cpu.json``
    and the ready word is the load's ``started``.
    """
    work = Path(work).resolve()
    root = FakeRoot(work / 'root')
    root.path('/proc/sys/kernel/random').mkdir(parents=True)
    root.path('/proc/sys/kernel/random/boot_id').write_text('signal-boot\n')
    zone = root.path('/sys/class/thermal/thermal_zone0')
    zone.mkdir(parents=True)
    (zone / 'temp').write_text('42000\n')
    (zone / 'type').write_text('soc\n')
    results = work / 'results'
    results.mkdir()
    (results / 'baseline.json').write_text(json.dumps({'status': 'pass', 'boot_id': 'signal-boot'}))
    interpreter = write_interpreter(work / 'interpreter', root)
    tools = write_signal_tools(work, ['stress-ng'])
    return _start(work, root, interpreter, tools, 'workloads.py', ['launcher.py', 'launch', 'cpu'],
                  stdin=json.dumps({**command_plan([StressNg().cpu(120)]), 'output': str(results)}).encode(),
                  document=results / 'cpu.json', ready=('started',))


# adapter: may change in Phases 4-7
PROFILE_TOOLS = ('btrfs', 'mkfs.btrfs', 'losetup', 'mount', 'umount', 'create-profile', 'create-snapshot',
                 'rename-profile', 'delete-profile', 'delete-snapshot', 'findmnt')


# adapter: may change in Phases 4-7
def start_family_scenario(work, family):
    """A family file as a file from an empty directory, stopped at its signalled point.

    'product' runs mediabox_service.py (the pins' product_features.py) and returns once
    Kodi's stop was requested (the stop-wait loop then runs until a signal); 'profile'
    runs profile-lifecycle and returns once the TERM-ignoring ``btrfs send`` and its
    receiver are running.
    """
    work = Path(work).resolve()
    root = FakeRoot(work / 'root')
    if family == 'product':
        name, request, tools, ready = 'product_features.py', {}, ('systemctl', 'pgrep'), ('stop',)
        argv = ['mediabox_service.py', 'run']
        root.path('/etc/profile_origin').write_text('origin_stock_name=@TV-Media-Box_101_stock\n')
        display = root.path('/sys/class/drm/card0-HDMI-A-1')
        display.mkdir(parents=True)
        (display / 'status').write_text('connected\n')
        (work / 'kodi-state').write_text('active\n')
    elif family == 'profile':
        name, request, tools = 'profile_features.py', {'action': 'profile-lifecycle'}, PROFILE_TOOLS
        argv = [name]
        ready = ('started', 'receiving')
        root.path('/etc/profile_origin').write_text('origin_stock_name=@Desktop_101_stock\n')
    else:
        raise ValueError('unknown family: ' + family)
    interpreter = write_interpreter(work / 'interpreter', root)
    tools = write_signal_tools(work, tools)
    return _start(work, root, interpreter, tools, name, argv, stdin=json.dumps(request).encode(), ready=ready,
                  family=family)
