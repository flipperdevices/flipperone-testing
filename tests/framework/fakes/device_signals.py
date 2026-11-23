"""Device files started as files on this machine and signalled while their load or cleanup runs.

Two kinds of code live here and every block is marked:

- frozen contract: what gives a pin its meaning. Each block sits between
  ``# frozen-contract: begin <name>`` and ``# frozen-contract: end <name>``; a pin
  module holds the sha256 of every such segment, so changing one fails a pin test
  until that pin module is edited as well.
- adapter: where today's device files live and how they are started. Each block
  starts with ``# adapter: may change in Phases 4-7``.

Every fake tool is written into a directory named ``fone-pin-fake-bin`` and every
process it forks ends its argv with ``fone-pin-fake``, so ``pgrep -f fone-pin-fake``
finds any survivor whatever argv the device code passes. Each tool appends its pid
(and its child's pid) to ``<work>/pids.txt`` and its event words to
``<work>/events.txt``. No device, root or network is needed, on macOS or Linux.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from tests.framework.fakes.device_root import FakeRoot, device_file, write_interpreter


# frozen-contract: begin signal-tools
MARKER = 'fone-pin-fake'
BIN_NAME = 'fone-pin-fake-bin'

TOOL_PRELUDE = r'''import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

WORK = Path(WORK_TEXT)


def event(word):
    with (WORK / 'events.txt').open('a') as stream:
        stream.write(word + '\n')


def record(pid):
    with (WORK / 'pids.txt').open('a') as stream:
        stream.write(str(pid) + '\n')


def sleep_forever():
    while True:
        time.sleep(1)


def unexpected():
    print('unexpected call: ' + ' '.join(sys.argv), file=sys.stderr)
    raise SystemExit(10)


record(os.getpid())
argv = sys.argv[1:]
'''

# The grandchild ignores SIGTERM before it reports ready; only SIGKILL ends it.
GRANDCHILD = (
    'import signal, time\n'
    'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
    'print("ready", flush=True)\n'
    'while True:\n'
    '    time.sleep(1)\n'
)

# A CPU load that ignores SIGTERM (writing `term` each time) and forks a
# TERM-ignoring grandchild in its own process group.
STRESS_NG = r'''
signal.signal(signal.SIGTERM, lambda signum, frame: event('term'))
child = subprocess.Popen([sys.executable, '-I', '-c', GRANDCHILD_TEXT, MARKER_TEXT],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
child.stdout.readline()
record(child.pid)
event('started')
sleep_forever()
'''

# kodi.service whose stop never takes effect: Kodi keeps running until the unit is started again.
SYSTEMCTL = r'''
state = WORK / 'kodi-state'
if argv == ['is-active', 'kodi.service']:
    print(state.read_text().strip())
elif argv == ['stop', 'kodi.service']:
    event('stop')
elif argv == ['start', '--no-block', 'kodi.service']:
    state.write_text('active\n')
    event('start')
else:
    unexpected()
'''

PGREP = r'''
if argv != ['-x', 'kodi.bin']:
    unexpected()
'''

# `send` ignores SIGTERM (writing `term` each time); `receive` exits 0 on SIGTERM.
BTRFS = r'''
if argv[:2] == ['subvolume', 'show'] and len(argv) == 3:
    print(argv[2])
    print('\tFlags: \t\t\treadonly')
elif argv[:2] == ['subvolume', 'create'] and len(argv) == 3:
    Path(argv[2]).mkdir()
elif argv[:1] == ['send'] and len(argv) == 2:
    signal.signal(signal.SIGTERM, lambda signum, frame: event('term'))
    event('started')
    sleep_forever()
elif argv[:1] == ['receive'] and len(argv) == 2:
    signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(0))
    event('receiving')
    sleep_forever()
else:
    unexpected()
'''

LOSETUP = r'''
image = WORK / 'loop-image'
if argv[:2] == ['--find', '--show'] and len(argv) == 3:
    image.write_text(argv[2])
    print('/dev/loop7')
elif argv == ['--noheadings', '--output', 'BACK-FILE', '/dev/loop7']:
    print(image.read_text())
elif argv[:3] == ['--json', '--list', '--associated'] and argv[4:] == ['--output', 'NAME,BACK-FILE']:
    attached = image.exists() and image.read_text() == argv[3]
    print(json.dumps({'loopdevices': [{'name': '/dev/loop7', 'back-file': argv[3]}] if attached else []}))
elif argv[:1] == ['--detach'] and len(argv) == 2:
    event('detach')
else:
    unexpected()
'''

FINDMNT = r'''
if argv == ['-n', '-o', 'FSTYPE', '/']:
    print('btrfs')
elif argv == ['-n', '-o', 'UUID', '/']:
    print('11111111-1111-1111-1111-111111111111')
else:
    unexpected()
'''

SUCCEED = r'''
pass
'''

SIGNAL_TOOLS = {
    'stress-ng': STRESS_NG, 'systemctl': SYSTEMCTL, 'pgrep': PGREP, 'btrfs': BTRFS, 'losetup': LOSETUP,
    'findmnt': FINDMNT, 'mount': "\nevent('mount')\n", 'umount': "\nevent('umount')\n",
    'mkfs.btrfs': "\nevent('mkfs')\n", 'create-profile': SUCCEED, 'create-snapshot': SUCCEED,
    'rename-profile': SUCCEED, 'delete-profile': SUCCEED, 'delete-snapshot': SUCCEED,
}


def write_signal_tools(work, names):
    """Write the fake tools ``names`` into ``<work>/fone-pin-fake-bin``; return that directory."""
    work = Path(work).resolve()
    directory = work / BIN_NAME
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        tool = directory / name
        tool.write_text('#!' + sys.executable + ' -I\n'
                        + 'WORK_TEXT = ' + repr(str(work)) + '\n'
                        + 'MARKER_TEXT = ' + repr(MARKER) + '\n'
                        + 'GRANDCHILD_TEXT = ' + repr(GRANDCHILD) + '\n'
                        + TOOL_PRELUDE + SIGNAL_TOOLS[name])
        tool.chmod(0o755)
    return directory
# frozen-contract: end signal-tools


# frozen-contract: begin signal-helpers
SIGNAL_GAP = 0.3            # seconds between the two signals of a double-signal pin
SETTLE_SECONDS = 0.5        # wait after exit before a survivor counts as alive
RUNNER_EXIT_TIMEOUT = 10    # seconds the runner may take to exit after a signal
FAMILY_EXIT_TIMEOUT = 20    # seconds a family file may take to exit after a signal
START_TIMEOUT = 60          # seconds a started file may take to reach the signalled point


def process_state(pid):
    """``(state, command line)`` of a live pid, or None once it is gone."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return None
    proc = Path('/proc') / str(pid)
    if sys.platform.startswith('linux') and proc.is_dir():
        try:
            state = (proc / 'stat').read_text().rsplit(')', 1)[1].split()[0]
            command = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
        except (OSError, IndexError):
            return None
        return state, command
    shown = subprocess.run(['ps', '-o', 'stat=', '-o', 'command=', '-p', str(pid)],
                           capture_output=True, text=True, timeout=10).stdout.strip()
    if not shown:
        return None
    state, _, command = shown.partition(' ')
    return state, command.strip()


def alive(pid):
    """The pid runs, is not a zombie and is still one of these fakes (a reused pid is not)."""
    state = process_state(pid)
    return state is not None and not state[0].startswith('Z') and MARKER in state[1]


def kill_recorded(running):
    """SIGKILL every recorded fake pid and reap the started process; used in every test's teardown."""
    try:
        for pid in running.pids():
            if alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    finally:
        if running.process.poll() is None:
            running.process.kill()
        running.process.wait(timeout=30)
    deadline = time.monotonic() + 10
    while any(alive(pid) for pid in running.pids()) and time.monotonic() < deadline:
        time.sleep(0.05)


def wait_for_line(path, word, timeout):
    """Poll every 0.05 s until ``word`` is a whole line of ``path``."""
    path = Path(path)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and word in path.read_text().splitlines():
            return
        time.sleep(0.05)
    text = path.read_text() if path.exists() else '<missing>'
    raise AssertionError(f'{word!r} did not appear in {path} within {timeout} s: {text!r}')
# frozen-contract: end signal-helpers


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
        return self.reply()['ok'] is False

    def cleanup_outcome(self):
        """'passed' or 'failed' for the family's cleanup step, None if the journal has none."""
        rows = [row for row in self.journal() if row['title'] == CLEANUP_STEPS[self.family]]
        if len(rows) > 1:
            raise RuntimeError(f'the cleanup step appears {len(rows)} times: {self.journal()}')
        return rows[0]['status'] if rows else None


# adapter: may change in Phases 4-7
def _start(work, root, interpreter, tools, name, argv, *, stdin=None, document=None, ready=(), family=None):
    """Copy device file ``name`` alone into an empty directory and start it there through the interpreter fake."""
    alone = work / 'alone'
    alone.mkdir()
    copy = alone / argv[0]
    shutil.copyfile(device_file(name), copy)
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
                wait_for_line(running.events_file, word, START_TIMEOUT)
            except AssertionError as error:
                raise AssertionError(str(error) + '\n' + running.output()) from None
    except BaseException:
        kill_recorded(running)
        raise
    return running


# adapter: may change in Phases 4-7
def start_runner_load(work):
    """Today's runner as a file, running the cpu stage with a TERM-ignoring load and grandchild."""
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
    return _start(work, root, interpreter, tools, 'workloads.py',
                  ['dut_runner.py', '--output', str(results), 'cpu', '--seconds', '120'],
                  document=results / 'cpu.json', ready=('started',))


# adapter: may change in Phases 4-7
PROFILE_TOOLS = ('btrfs', 'mkfs.btrfs', 'losetup', 'mount', 'umount', 'create-profile', 'create-snapshot',
                 'rename-profile', 'delete-profile', 'delete-snapshot', 'findmnt')


# adapter: may change in Phases 4-7
def start_family_scenario(work, family):
    """A family file as a file from an empty directory, stopped at its signalled point.

    'product' runs mediabox and returns once Kodi's stop was requested (the stop-wait
    loop then runs until a signal); 'profile' runs profile-lifecycle and returns once
    the TERM-ignoring ``btrfs send`` and its receiver are running.
    """
    work = Path(work).resolve()
    root = FakeRoot(work / 'root')
    if family == 'product':
        name, request, tools, ready = 'product_features.py', {'action': 'mediabox'}, ('systemctl', 'pgrep'), ('stop',)
        root.path('/etc/profile_origin').write_text('origin_stock_name=@TV-Media-Box_101_stock\n')
        display = root.path('/sys/class/drm/card0-HDMI-A-1')
        display.mkdir(parents=True)
        (display / 'status').write_text('connected\n')
        (work / 'kodi-state').write_text('active\n')
    elif family == 'profile':
        name, request, tools = 'profile_features.py', {'action': 'profile-lifecycle'}, PROFILE_TOOLS
        ready = ('started', 'receiving')
        root.path('/etc/profile_origin').write_text('origin_stock_name=@Desktop_101_stock\n')
    else:
        raise ValueError('unknown family: ' + family)
    interpreter = write_interpreter(work / 'interpreter', root)
    tools = write_signal_tools(work, tools)
    return _start(work, root, interpreter, tools, name, [name], stdin=json.dumps(request).encode(), ready=ready,
                  family=family)
