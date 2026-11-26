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
import socket
import subprocess
import sys
import threading

from fone_testing.platforms.linux.tools import StressNg
from fone_testing.platforms.linux.workloads import command_plan
from tests.framework.fakes.device_root import FakeRoot, device_closure, write_interpreter
from tests.framework.fakes.frozen.signal_tools import (BIN_NAME, MARKER, START_TIMEOUT, TOOL_PRELUDE, kill_recorded,
                                                       wait_for_line, write_signal_tools)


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
        # The stalling panel of a split product scenario (start_split_scenario); the caller closes it.
        self.listener = None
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
        return self.reply()['status'] == 'failed'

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
    runs profile_tools_lifecycle.py (the pins' profile_features.py) and returns once the
    TERM-ignoring ``btrfs send`` and its receiver are running.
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
        name, request, tools = 'profile_features.py', {}, PROFILE_TOOLS
        argv = ['profile_tools_lifecycle.py', 'run']
        ready = ('started', 'receiving')
        root.path('/etc/profile_origin').write_text('origin_stock_name=@Desktop_101_stock\n')
    else:
        raise ValueError('unknown family: ' + family)
    interpreter = write_interpreter(work / 'interpreter', root)
    tools = write_signal_tools(work, tools)
    return _start(work, root, interpreter, tools, name, argv, stdin=json.dumps(request).encode(), ready=ready,
                  family=family)


# adapter: may change in Phases 4-7
class StallingPanel:
    """A remote panel on 127.0.0.1 that accepts one connection and never answers it.

    It appends ``accepted`` to the events file once the scenario has connected and
    ``closed`` once the scenario has closed that connection, then calls ``on_close`` (a
    test sets it to send its next signal the moment the first one took effect).
    """

    def __init__(self, events_file):
        self.events_file = Path(events_file)
        self.on_close = None
        self.finished = threading.Event()
        self._stopping = threading.Event()
        self._server = socket.create_server(('127.0.0.1', 0))
        self._server.settimeout(0.1)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _event(self, word):
        with self.events_file.open('a') as stream:
            stream.write(word + '\n')

    def _serve(self):
        try:
            while not self._stopping.is_set():
                try:
                    connection, _ = self._server.accept()
                    break
                except TimeoutError:
                    continue
            else:
                return
            with connection:
                connection.settimeout(0.1)
                self._event('accepted')
                while not self._stopping.is_set():
                    try:
                        if not connection.recv(65536):
                            break
                    except TimeoutError:
                        continue
                    except OSError:
                        break  # a reset closes it too
                else:
                    return
                self._event('closed')
                if self.on_close is not None:
                    self.on_close()
        finally:
            self.finished.set()

    def close(self):
        self._stopping.set()
        self._thread.join(timeout=10)
        self._server.close()


# adapter: may change in Phases 4-7
# The main pid of flipctl.service in the fake root of apps_remove, and the HOME in its environment.
FLIPCTL_MAIN_PID = 4242
FLIPCTL_HOME = '/var/tmp/flipctl-service-home'
MAIN_PID_QUESTION = "['show', 'flipctl.service', '--property=MainPID', '--value']"
# systemctl asked for flipctl.service's main pid: never answers.
SYSTEMCTL_BLOCKED = (f'\nif argv != {MAIN_PID_QUESTION}:\n    unexpected()\n'
                     "event('blocked')\nsleep_forever()\n")
SYSTEMCTL_MAIN_PID = f'\nif argv != {MAIN_PID_QUESTION}:\n    unexpected()\nprint({FLIPCTL_MAIN_PID})\n'
# name -> (fake systemctl or None, a stalling panel, the ready word): where each split product file is signalled
# (linux_update, the split profile file the pins do not start, has its own branch in start_split_scenario).
SPLIT_SCENARIOS = {
    'flipctl_ipc': (SYSTEMCTL_BLOCKED, False, 'blocked'),
    'apps_lifecycle': (SYSTEMCTL_BLOCKED, False, 'blocked'),
    'flipctl_frame': (None, True, 'accepted'),
    'apps_unknown': (None, True, 'accepted'),
    'apps_remove': (SYSTEMCTL_MAIN_PID, True, 'accepted'),
}
# The shipped updater linux_update looks for before its volume; nothing calls it before the signalled point.
UPDATE_PROFILE = '\nunexpected()\n'
# btrfs whose send and receive seed the volume at once, so profile_tools_lifecycle reaches its first tool call.
SEEDING_BTRFS = r'''
if argv[:2] == ['subvolume', 'show'] and len(argv) == 3:
    print(argv[2])
    print('\tFlags: \t\t\treadonly')
elif argv[:2] == ['subvolume', 'create'] and len(argv) == 3:
    Path(argv[2]).mkdir()
elif argv[:1] == ['send'] and len(argv) == 2:
    event('sent')
elif argv[:1] == ['receive'] and len(argv) == 2:
    sys.stdin.read()
    event('received')
else:
    unexpected()
'''
# create-profile, started through _profile_volume.run in its own session: ignores SIGTERM (writing `term` each
# time) and records its pid, so only run()'s stop_process (its SIGKILL) ends it.
STALLING_CREATE_PROFILE = r'''
signal.signal(signal.SIGTERM, lambda signum, frame: event('term'))
(WORK / 'stalled.pid').write_text(str(os.getpid()))
event('creating')
sleep_forever()
'''


# adapter: may change in Phases 4-7
def _write_tool(tools, work, name, body):
    """A fake tool ``name`` that is not in the frozen set, written with the frozen prelude (pid and marker)."""
    tool = tools / name
    tool.write_text('#!' + sys.executable + ' -I\n' + 'WORK_TEXT = ' + repr(str(work)) + '\n'
                    + 'MARKER_TEXT = ' + repr(MARKER) + '\n' + TOOL_PRELUDE + body)
    tool.chmod(0o755)


# adapter: may change in Phases 4-7
def start_split_scenario(work, name):
    """Split file ``name`` started from an empty directory with its helper, at its signalled point.

    flipctl_ipc and apps_lifecycle wait for a ``systemctl show`` that never answers (before
    apps_lifecycle owns a private home); flipctl_frame, apps_unknown and apps_remove wait for
    a panel that never answers its first request (apps_remove once its app fixture exists in
    the HOME of the fake flipctl.service). The fake systemctl is written with the frozen
    prelude, so it records its pid and carries the marker. linux_update runs on the profile
    pin's fake root and frozen tools (plus a fake ``update-profile``) and, like that pin,
    stops at the TERM-ignoring ``btrfs send`` of its volume. profile_tools_lifecycle (which
    the profile pin stops at that send) gets a btrfs that seeds at once and stops at its
    first ``_profile_volume.run`` call, a TERM-ignoring ``create-profile`` in its own session.
    """
    work = Path(work).resolve()
    root = FakeRoot(work / 'root')
    if name == 'profile_tools_lifecycle':
        root.path('/etc/profile_origin').write_text('origin_stock_name=@Desktop_101_stock\n')
        interpreter = write_interpreter(work / 'interpreter', root)
        tools = write_signal_tools(work, PROFILE_TOOLS)
        _write_tool(tools, work, 'btrfs', SEEDING_BTRFS)
        _write_tool(tools, work, 'create-profile', STALLING_CREATE_PROFILE)
        return _start(work, root, interpreter, tools, 'profile_tools_lifecycle.py',
                      ['profile_tools_lifecycle.py', 'run'], stdin=b'{}', ready=('creating',), family='profile')
    if name == 'linux_update':
        root.path('/etc/profile_origin').write_text('origin_stock_name=@Desktop_101_stock\n')
        interpreter = write_interpreter(work / 'interpreter', root)
        tools = write_signal_tools(work, PROFILE_TOOLS)
        _write_tool(tools, work, 'update-profile', UPDATE_PROFILE)
        return _start(work, root, interpreter, tools, 'linux_update.py', ['linux_update.py', 'run'],
                      stdin=json.dumps({'build': '200'}).encode(), ready=('started', 'receiving'), family='profile')
    systemctl, stalls, ready = SPLIT_SCENARIOS[name]
    if name == 'apps_remove':
        proc = root.path(f'/proc/{FLIPCTL_MAIN_PID}')
        proc.mkdir(parents=True)
        (proc / 'environ').write_bytes(b'HOME=' + FLIPCTL_HOME.encode() + b'\0')
        root.path(FLIPCTL_HOME).mkdir()
    interpreter = write_interpreter(work / 'interpreter', root)
    tools = work / BIN_NAME
    tools.mkdir()
    if systemctl is not None:
        _write_tool(tools, work, 'systemctl', systemctl)
    listener = StallingPanel(work / 'events.txt') if stalls else None
    try:
        running = _start(work, root, interpreter, tools, name + '.py', [name + '.py', 'run'],
                         stdin=json.dumps({'port': listener.port} if stalls else {}).encode(), ready=(ready,))
    except BaseException:
        if listener is not None:
            listener.close()
        raise
    running.listener = listener
    return running
