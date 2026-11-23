"""Frozen: the signal fakes and the helpers that observe them (see the package docstring)."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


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

# The grandchild ignores SIGTERM and records its own pid before it reports ready, so a
# failed start cannot leave it unrecorded; only SIGKILL ends it.
GRANDCHILD = (
    'import os, signal, sys, time\n'
    'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
    'with open(sys.argv[2], "a") as stream:\n'
    '    stream.write(str(os.getpid()) + "\\n")\n'
    'print("ready", flush=True)\n'
    'while True:\n'
    '    time.sleep(1)\n'
)

# A CPU load that ignores SIGTERM (writing `term` each time) and forks a
# TERM-ignoring grandchild in its own process group.
STRESS_NG = r'''
signal.signal(signal.SIGTERM, lambda signum, frame: event('term'))
child = subprocess.Popen([sys.executable, '-I', '-c', GRANDCHILD_TEXT, MARKER_TEXT, str(WORK / 'pids.txt')],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
child.stdout.readline()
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


SIGNAL_GAP = 0.3            # seconds between the two signals of a double-signal pin
SETTLE_SECONDS = 0.5        # wait after exit before a survivor counts as alive
RUNNER_EXIT_TIMEOUT = 30    # seconds the runner may take to exit after a signal (any kill grace fits)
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


def wait_for_line(path, word, timeout, process=None, after=0):
    """Poll every 0.05 s until ``word`` (or any word of a tuple) is a whole line of ``path``.

    Only lines past the first ``after`` count. Raises RuntimeError at once when ``process``
    ends first, and TimeoutError after ``timeout``: a file that never reaches the awaited
    point is a harness or start error, never an assertion a pin could count as its expected
    failure.
    """
    path = Path(path)
    words = (word,) if isinstance(word, str) else tuple(word)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and any(value in path.read_text().splitlines()[after:] for value in words):
            return
        if process is not None and process.poll() is not None:
            text = path.read_text() if path.exists() else '<missing>'
            raise RuntimeError(f'the started file exited ({process.returncode}) before {words!r} appeared in '
                               f'{path}: {text!r}')
        time.sleep(0.05)
    text = path.read_text() if path.exists() else '<missing>'
    raise TimeoutError(f'{words!r} did not appear in {path} within {timeout} s: {text!r}')
