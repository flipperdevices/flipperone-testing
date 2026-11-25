"""A golden Nightly: today's device stage code reached through the real host path, with fake tools.

The domain calls of a Nightly run through the real ``Workloads._stage``, the real
``Commands.run``/``background``/``transfer`` and ``LocalShell`` (tests/framework/fakes/
local_dut.py). Only the ``subprocess`` name that ``commands.py`` uses is proxied: a
``python3 -B <remote>/scenarios/<name>.py`` launch runs the scenario in-process against a
fake ``/proc`` and ``/sys`` (the guards before it are not run), and the host
``iperf3 -c`` is the frozen ``host_iperf``. The
real ``Suite.collect`` then archives ``results/`` with the real ``tar`` behind a sudo
shim, and the report reads that archive.

Everything here is adapter code: how today's device code is located, started and
reached — the fake root layout, argv interpretation, the subprocess proxy, patches of the
scenario modules, and how a device condition is encoded as the stage's exit code and reply
(``stage_outcome``). Each block starts with ``# adapter: may change in Phases 4-7``;
Phases 4 and 6 adapt only these blocks when the runner is replaced.

What gives the pins their meaning — the fake tool outputs and the stream each line goes
to, the numeric values, the device state and the stage sequence of a Nightly — is frozen
contract in tests/framework/fakes/frozen/stage_tools.py and nightly.py. The pin modules
hand the frozen sequence to ``run_golden_nightly``.
"""
from contextlib import ExitStack, contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from unittest import mock

from fone_testing.domains.compute.selftests import SELFTESTS
from fone_testing.execution.profiles import REQUIRED_PHASES
from fone_testing.execution.qualification import Suite
from fone_testing.infrastructure.transports import commands as commands_module
from fone_testing.platforms.linux.scenarios import Scenarios, scenario_reply
from fone_testing.platforms.linux.workloads import Workloads
from tests.framework.fakes import scenario_loader
from tests.framework.fakes.frozen.nightly import (BOOT_BEFORE, CPU_FREQUENCY_KHZ, DMESG_BOOT, NETWORK_COUNTERS,
                                                  THERMAL_ZONE)
from tests.framework.fakes.frozen.signal_tools import GRANDCHILD, MARKER, alive
from tests.framework.fakes.frozen.stage_tools import TOOL_NAMES, TOOL_SOURCE, host_iperf
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context


# adapter: may change in Phases 4-7
# How a device condition reaches the host: the stage's exit code and the reply envelope it
# prints. The Phase 7 envelope changed only this table and stage_outcome below.
ABSENT_SD = {'status': 'missing_removable', 'error': 'No SD card is visible to the DUT'}
ABSENT_SD_ENVELOPE = {'status': 'failed', 'value': ABSENT_SD, 'error': ABSENT_SD['error'],
                      'error_code': 'missing_removable', 'diagnostics': {}, 'steps': []}
STAGE_CONDITIONS = {
    # The reply of a stage that found no removable card (on the removable stage this comes
    # from the real stage scenario in the pins; here it is sent by another stage).
    'absent-sd': (1, ABSENT_SD_ENVELOPE),
    # The same reply, but the stage itself ended with an exit code of its own (exit 2).
    'absent-sd-with-runner-error': (2, ABSENT_SD_ENVELOPE),
    # The stage ended normally without completing: a failed envelope at exit 0.
    'incomplete': (0, {'status': 'failed', 'value': {'status': 'incomplete'}, 'error': 'Selftests incomplete',
                       'diagnostics': {}, 'steps': []}),
}
# The stages the host starts as a launch of their tool commands.
LAUNCH_STAGES = ('cpu', 'memory', 'network-server')


def stage_outcome(stage, condition, document=None):
    """What the host does with one stage on a device condition, through today's ``Workloads._stage``.

    ``condition`` is ``'pass'`` (the stage completed and wrote ``document`` as its stage
    document) or a key of ``STAGE_CONDITIONS``. The envelope goes through the real
    ``Scenarios.reply`` with the options ``_stage`` gives. Returns what the host returns,
    or raises what it raises.
    """
    if condition == 'pass':
        returncode, reply = 0, {'status': 'passed', 'value': document, 'error': None, 'diagnostics': {}, 'steps': []}
    else:
        returncode, reply = STAGE_CONDITIONS[condition]
    context = SimpleNamespace(remote='/var/tmp/fone-nightly-outcome', reporting=None)

    def run(*_args, label, envelope, check=None, attach=None, failure=None, errors=None, budget=None, **_options):
        # Every stage replies through dut.scenarios.run as an envelope.
        assert envelope is True
        return Scenarios(context).reply(json.dumps(reply).encode(), returncode, label, budget=budget,
                                        check=True if check is None else check, attach=attach, failure=failure,
                                        errors=errors)

    context.dut = SimpleNamespace(scenarios=SimpleNamespace(run=run))
    if stage in LAUNCH_STAGES:
        return Workloads(context)._stage(stage, commands=[{'argv': ['true'], 'timeout_seconds': 1}])
    return Workloads(context)._stage(stage)


# adapter: may change in Phases 4-7
# The launcher announces a server once its port listens while the command runs, and refuses a
# port that listens before. The fake iperf3 answers at once; a DUT server listens from its start
# until its one client is done. A server command therefore runs behind this stand-in: it lists
# port 5207 (0x1457) in the fake /proc/net/tcp, runs the fake tool, stays a moment longer so the
# launcher sees a running server that listens, and leaves the port free for the next start.
TCP_HEADER = ('  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid'
              '  timeout inode\n')
SERVER_ROW = ('   0: 0A00020A:1457 00000000:0000 0A 00000000:00000000 00:00000000 00000000'
              '     0        0 12345 1 0000000000000000 100 0 0 10 0\n')
LISTENING_SERVER = r'''
import subprocess, sys, time
table, header, row = sys.argv[1:4]
with open(table, "w") as stream:
    stream.write(header + row)
try:
    code = subprocess.call(sys.argv[4:])
    time.sleep(0.3)
finally:
    with open(table, "w") as stream:
        stream.write(header)
sys.exit(code)
'''


class _ListeningServers:
    """The ``subprocess`` module as the in-process runner sees it: a server command runs behind LISTENING_SERVER."""

    def __init__(self, table):
        self._table = table

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def Popen(self, argv, *args, **kwargs):
        if list(argv[:2]) == ['iperf3', '--server']:
            argv = [sys.executable, '-c', LISTENING_SERVER, str(self._table), TCP_HEADER, SERVER_ROW, *argv]
        return subprocess.Popen(argv, *args, **kwargs)


def normalise(path):
    """``history/<stage>-<digits>/`` becomes ``history/<stage>-<n>/``."""
    return re.sub(r'history/([^/]+?)-[0-9]+/', r'history/\1-<n>/', path)


def _write_tool(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!' + sys.executable + '\n' + source)
    path.chmod(0o755)


def _write_root(root):
    """The fake DUT: dut-root (proc, sys, dmesg), remote (tools), sd, output."""
    dut = root / 'dut-root'
    files = {
        'proc/sys/kernel/random/boot_id': BOOT_BEFORE,
        'proc/meminfo': 'MemTotal:       16318412 kB\nMemFree:        15000000 kB',
        'proc/cpuinfo': 'processor\t: 0\nBogoMIPS\t: 48.00',
        'proc/mounts': '/dev/sda4 / ext4 rw,relatime 0 0',
        'proc/cmdline': 'console=ttyS0,1500000 root=/dev/sda4 rw',
        'proc/uptime': '100.00 700.00',
        # Nothing listens until a server command runs (_ListeningServers).
        'proc/net/tcp': TCP_HEADER.rstrip('\n'),
        'sys/class/thermal/thermal_zone0/type': THERMAL_ZONE[0],
        'sys/class/thermal/thermal_zone0/temp': str(THERMAL_ZONE[1]),
        'sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq': str(CPU_FREQUENCY_KHZ),
        'dmesg.txt': DMESG_BOOT,
    }
    for name, value in NETWORK_COUNTERS.items():
        files['sys/class/net/end0/statistics/' + name] = str(value)
    for relative, text in files.items():
        path = dut / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if relative == 'dmesg.txt' else text + '\n')
    remote = root / 'remote'
    (remote / 'tools').mkdir(parents=True)
    for name in TOOL_NAMES:
        _write_tool(remote / 'tools/bin' / name, TOOL_SOURCE)
    for relative in SELFTESTS:
        _write_tool(remote / 'tools/selftests' / relative, TOOL_SOURCE)
    # The bundle's checksum list, as the build writes it: the host digests it for the launch guard.
    tools = remote / 'tools'
    (tools / 'SHA256SUMS').write_text(''.join(
        hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.relative_to(tools).as_posix() + '\n'
        for path in sorted(tools.rglob('*')) if path.is_file()))
    (root / 'sd').mkdir()
    (root / 'output').mkdir()
    return dut, remote


class _Finished:
    """A background runner that already ran (or runs when its plan stdin closes): alive at the first poll, then its exit code.

    It is no process, so it has no pid: ``None`` makes ``os.kill``/``os.killpg`` raise
    TypeError, where ``-1`` would signal every process of this user (and ``-pid`` init).
    """

    def __init__(self, argv, returncode):
        self.args, self.returncode, self.pid, self.stdin = argv, returncode, None, None
        self._polled = False

    def send_signal(self, sig):
        raise AssertionError(f'the golden background runner is not a process; signal {sig} not sent')

    def poll(self):
        if not self._polled:
            self._polled = True
            return None
        return self.returncode

    def wait(self, timeout=None):
        self._polled = True
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


class _Subprocess:
    """The ``subprocess`` module as commands.py sees it; only the device runner and host iperf3 differ."""

    def __init__(self, golden):
        self._golden = golden

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def _runner_args(self, argv):
        """``start(stdin) -> (exit code, stdout)`` of a device scenario launch; None otherwise."""
        argv = list(argv)
        if argv[:2] != ['sh', '-c'] or len(argv) != 3:
            return None
        parts = shlex.split(argv[2])
        scenarios = str(self._golden.remote / 'scenarios') + '/'
        for index in range(len(parts) - 1):
            # health starts `python3`, a stage on the tool bundle the system interpreter by path.
            if parts[index] not in ('python3', '/usr/bin/python3'):
                continue
            script = parts[index + 2] if parts[index + 1] == '-B' and index + 2 < len(parts) else ''
            if script.startswith(scenarios) and script.endswith('.py'):
                name, words = script[len(scenarios):-len('.py')], parts[index + 3:]
                return lambda stdin: self._golden.run_scenario(name, words, stdin=stdin)
        return None

    def run(self, argv, *args, **kwargs):
        runner_args = self._runner_args(argv)
        if runner_args is not None:
            # A launch stage reads its command plan from stdin.
            returncode, stdout = runner_args(kwargs.get('input'))
            return subprocess.CompletedProcess(argv, returncode, stdout, None)
        if list(argv[:2]) == ['iperf3', '-c']:
            returncode, stdout = host_iperf(argv)
            return subprocess.CompletedProcess(argv, returncode, stdout, None)
        return subprocess.run(argv, *args, **kwargs)

    def Popen(self, argv, *args, **kwargs):
        runner_args = self._runner_args(argv)
        if runner_args is None:
            return subprocess.Popen(argv, *args, **kwargs)
        stream = kwargs.get('stdout')
        process = _Finished(argv, None)
        if kwargs.get('stdin') == subprocess.PIPE:
            # A background launch: the runner runs when the host closes the plan's stdin.
            process.stdin = _PlanPipe(self._golden, runner_args, process, stream)
        else:
            process.returncode = _run_into(self._golden, runner_args, None, stream)
        self._golden.background.append(process)
        return process


def _run_into(golden, runner_args, stdin, stream):
    """Run the in-process runner with ``stdin`` and write its stdout where the host's log is; its exit code."""
    returncode, stdout = runner_args(stdin)
    if stream is not None:
        stream.write(stdout)
        stream.flush()
    return returncode


class _PlanPipe:
    """The stdin of a golden background runner: what the host writes is the runner's stdin on close."""

    def __init__(self, golden, runner_args, process, stream):
        self._golden, self._runner_args, self._process, self._stream = golden, runner_args, process, stream
        self._data = b''

    def write(self, data):
        self._data += data
        return len(data)

    def close(self):
        self._process.returncode = _run_into(self._golden, self._runner_args, self._data, self._stream)


# adapter: may change in Phases 4-7
# Top-level packages the device code never has on the DUT.
HOST_ONLY_PACKAGES = ('fone_testing', 'tests', 'pytest', '_pytest', 'allure', 'allure_commons', 'allure_pytest')


@contextmanager
def _device_imports_only():
    """While the in-process runner runs, this checkout and the test tools cannot be imported.

    Their entries in ``sys.modules`` are set to None (an import then raises ImportError, even
    through ``importlib.import_module``) and restored afterwards.
    """
    hidden = {name: module for name, module in sys.modules.items() if name.split('.')[0] in HOST_ONLY_PACKAGES}
    added = [name for name in HOST_ONLY_PACKAGES if name not in sys.modules]
    for name in [*hidden, *added]:
        sys.modules[name] = None
    try:
        yield
    finally:
        for name in added:
            sys.modules.pop(name, None)
        sys.modules.update(hidden)


class _AmpleDisk:
    """The ``shutil`` module as the in-process storage scenario sees it: at least 64 GiB free anywhere.

    The DUT has the space the storage stages check for; the fake fio file is sparse, so
    this machine's free space is not under test and cannot fail a pin.
    """

    def __getattr__(self, name):
        return getattr(shutil, name)

    @staticmethod
    def disk_usage(path):
        usage = shutil.disk_usage(path)
        return type(usage)(usage.total, usage.used, max(usage.free, 64 * 1024 ** 3))


@contextmanager
def _pinned(verified):
    """``pin_removable_mount`` for the fake card: its root as it is, without a descriptor or mount id."""
    yield Path(verified['root'])


# adapter: may change in Phases 4-7
class StageRoot:
    """The fake DUT on which a stage scenario runs in-process: the one dispatch of a scenario launch.

    The golden run starts every scenario through ``execute``; the stage tests
    (tests/framework/unit/test_stage_services.py) use ``run`` with a request, ``baseline``
    and ``tool``. ``_write_root`` lays out dut-root, remote (tools, results/), sd and output.
    """

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.dut_root, self.remote = _write_root(self.root)
        self.results = self.remote / 'results'
        # Programs a test puts first on PATH (tool); the golden run writes none, so every
        # executable under its root stays a frozen fake.
        self.first_bin = self.root / 'fone-pin-fake-bin'

    def execute(self, name, args, stdin=None, patches=()):
        """Run scenario ``name`` in-process, as ``python3 <name>.py <args>`` starts it; (exit code, stdout text).

        Loaded the DUT way, so ``_watchdog`` is the one module object the scenario reads
        PROC, SYS and subprocess from. ``patches`` ((module, name, value)) come on top.
        """
        module = scenario_loader.load(name)
        watchdog = scenario_loader.load('_watchdog')
        applied = [(watchdog, 'PROC', self.dut_root / 'proc'), (watchdog, 'SYS', self.dut_root / 'sys'),
                   (watchdog, 'subprocess', _ListeningServers(self.dut_root / 'proc/net/tcp'))]
        if name == 'storage':
            # The fake removable root is a plain directory: no mount id to pin, the space the DUT has.
            applied += [(module, 'pin_removable_mount', _pinned), (module, 'shutil', _AmpleDisk())]
        return self._in_process(module.main, args, stdin, [*applied, *patches])

    def run(self, name, words, request=None, patches=()):
        """Scenario ``name`` with ``words`` and ``request`` (output: results/ unless given) on stdin; (exit code, reply).

        The reply is the stage's envelope, checked against the exit code by the host's one parser.
        """
        stdin = json.dumps({'output': str(self.results), **(request or {})}).encode()
        code, text = self.execute(name, words, stdin, patches)
        return code, scenario_reply(text.encode(), code, 'dut-' + name)

    def baseline(self):
        """Record a passed baseline of the current boot with the real ``health.py baseline``; its reply."""
        code, reply = self.run('health', ['baseline'])
        assert (code, reply['value']['status']) == (0, 'pass'), reply
        return reply

    def tool(self, name, source):
        """Put the Python program ``source`` first on PATH as ``name``; its path."""
        path = self.first_bin / name
        _write_tool(path, source)
        return path

    def events(self):
        """The tool events the frozen fakes recorded, in order."""
        path = self.root / 'tool-events.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []

    def _in_process(self, main, args, stdin, patches):
        """``main(args)`` with ``patches`` ((module, name, value)), stdin and stdout, and no host package importable."""
        saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        original_stat = os.stat

        def device_stat(path, *more, **options):
            if str(path).startswith('/dev/'):
                return os.stat_result((stat.S_IFBLK | 0o660, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            return original_stat(path, *more, **options)

        captured = io.StringIO()
        first = [str(self.first_bin)] if self.first_bin.is_dir() else []
        environment = {'PATH': os.pathsep.join([*first, str(self.remote / 'tools/bin'), os.environ.get('PATH', '')]),
                       'FONE_FAKE_ROOT': str(self.root)}
        try:
            with ExitStack() as stack:
                for module, name, value in patches:
                    stack.enter_context(mock.patch.object(module, name, value))
                stack.enter_context(mock.patch.dict(os.environ, environment))
                stack.enter_context(mock.patch.object(os, 'stat', device_stat))
                stack.enter_context(redirect_stdout(captured))
                stack.enter_context(mock.patch.object(sys, 'stdin', io.StringIO((stdin or b'').decode())))
                stack.enter_context(_device_imports_only())
                returncode = main(list(args))
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)
        return returncode, captured.getvalue()


# adapter: may change in Phases 4-7
# A long-running program that ignores SIGTERM and forks a TERM-ignoring child (the frozen
# GRANDCHILD) in its own process group; both append their pids to PIDS_TEXT before the
# program goes on. Given ``--filename=<name>`` it keeps appending to that file in its cwd, as
# fio writes its job file. Only SIGKILL of the group ends it.
STUBBORN_LOAD = r'''
import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(PIDS_TEXT, "a") as stream:
    stream.write(str(os.getpid()) + "\n")
child = subprocess.Popen([sys.executable, "-I", "-c", GRANDCHILD_TEXT, MARKER_TEXT, PIDS_TEXT],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
child.stdout.readline()
name = next((value.split("=", 1)[1] for value in sys.argv[1:] if value.startswith("--filename=")), None)
while True:
    if name:
        with open(name, "ab") as data:
            data.write(bytes(4096))
    time.sleep(0.05)
'''


def stubborn_load(pids):
    """The source of STUBBORN_LOAD recording into the file ``pids``."""
    return (f'PIDS_TEXT = {str(pids)!r}\nGRANDCHILD_TEXT = {GRANDCHILD!r}\nMARKER_TEXT = {MARKER!r}\n'
            + STUBBORN_LOAD)


def recorded(pids):
    """The pids a STUBBORN_LOAD appended to ``pids``."""
    return [int(line) for line in Path(pids).read_text().split()] if Path(pids).exists() else []


def reap(pids):
    """SIGKILL every live recorded fake and its process group; every test that starts one calls this in finally."""
    for pid in pids:
        if alive(pid):
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


class GoldenRun:
    def __init__(self, suite, stages):
        self.suite, self.stages = suite, stages
        self.root, self.dut_root, self.remote, self.results = stages.root, stages.dut_root, stages.remote, stages.results
        self.output = suite.output
        self.removable_mount = str(self.root / 'sd')
        self.replies, self.stage_sequence = {}, []
        self.reference = None
        # Every stand-in for a background process the host started.
        self.background = []

    @property
    def dut(self):
        return self.suite.dut

    # Device state changes the Nightly sequence asks for.
    def kernel_event(self, line):
        with (self.dut_root / 'dmesg.txt').open('a') as dmesg:
            dmesg.write(line)

    def drop_packets(self, interface, count):
        path = self.dut_root / 'sys/class/net' / interface / 'statistics/rx_dropped'
        path.write_text(str(int(path.read_text()) + count) + '\n')

    def reboot(self, boot_id, dmesg):
        (self.dut_root / 'proc/sys/kernel/random/boot_id').write_text(boot_id + '\n')
        (self.dut_root / 'dmesg.txt').write_text(dmesg)

    def record_baseline_boot_id(self):
        """Give a saved baseline document the current boot id if it has none (it keeps its status)."""
        path = self.results / 'baseline.json'
        document = json.loads(path.read_text())
        document.setdefault('boot_id', (self.dut_root / 'proc/sys/kernel/random/boot_id').read_text().strip())
        path.write_text(json.dumps(document))

    def run_scenario(self, name, args, stdin=None):
        """Run scenario ``name`` in-process through the StageRoot, recording its reply; (exit code, stdout bytes)."""
        returncode, text = self.stages.execute(name, args, stdin)
        reply = json.loads(text.strip().splitlines()[-1])
        self.stage_sequence.append(reply['value']['stage'])
        self.replies[reply['value']['stage']] = reply
        return returncode, text.encode()

    # Reading the collected run.
    def _command(self, word):
        matches = [command for command in self.suite.shell.history if ' ' + word + ' ' in command]
        if len(matches) != 1:
            raise AssertionError(f'expected one {word!r} command, found {matches}')
        return shlex.split(matches[0])

    @property
    def tar_command(self):
        return self._command('tar')

    @property
    def rm_command(self):
        return self._command('rm')

    def members(self):
        with tarfile.open(self.output / 'dut-evidence.tar.gz', 'r:gz') as archive:
            return archive.getmembers()

    def archive_files(self):
        return tuple(sorted(normalise(member.name.removeprefix('./'))
                            for member in self.members() if member.isfile()))

    def documents(self):
        """Every JSON file of the archive, by its path without the leading './'."""
        values = {}
        with tarfile.open(self.output / 'dut-evidence.tar.gz', 'r:gz') as archive:
            for member in archive.getmembers():
                if member.isfile() and member.name.endswith('.json'):
                    values[member.name.removeprefix('./')] = json.loads(archive.extractfile(member).read())
        return values

    def text(self, name):
        with tarfile.open(self.output / 'dut-evidence.tar.gz', 'r:gz') as archive:
            return archive.extractfile('./' + name).read().decode()

    def tool_events(self):
        path = self.root / 'tool-events.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run_golden_nightly(root, sequence):
    """Run the ``(title, action)`` domain calls of ``sequence`` on fake tools, then the real Suite.collect.

    Returns a GoldenRun. The pin modules pass the frozen NIGHTLY_SEQUENCE.
    """
    stages = StageRoot(root)
    root, remote = stages.root, stages.remote
    shims = write_shims(root / 'shims')
    suite = local_context(root / 'output', remote, shims, factory=Suite)
    # The host's bundle is the one already in place: a tool launch builds its guard from it.
    # Suite.collect archives results/ because a launch passed the guard (remote_created).
    suite.args.tools_dir = str(remote / 'tools')
    golden = GoldenRun(suite, stages)
    with mock.patch.object(commands_module, 'subprocess', _Subprocess(golden)):
        for _title, action in sequence:
            action(golden)
        suite.results = [{'name': name, 'status': 'passed', 'seconds': 0} for name in REQUIRED_PHASES]
        with mock.patch.dict(os.environ):
            os.environ.pop('FO_LOG_DIR', None)
            os.environ.pop('FO_LEASE', None)
            suite.collect()
    return golden
