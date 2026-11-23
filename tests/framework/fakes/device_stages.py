"""A golden Nightly: today's device stage code reached through the real host path, with fake tools.

The domain calls of a Nightly run through the real ``Workloads._stage``, the real
``Commands.run``/``background``/``transfer`` and ``LocalShell`` (tests/framework/fakes/
local_dut.py). Only the ``subprocess`` name that ``commands.py`` uses is proxied: a
``python3 <remote>/dut_runner.py`` command runs the device runner in-process against a
fake ``/proc`` and ``/sys``, and the host ``iperf3 -c`` returns a canned document. The
real ``Suite.collect`` then archives ``results/`` with the real ``tar`` behind a sudo
shim, and the report reads that archive.

Two kinds of code live here and every block is marked:

- frozen contract: what gives a pin its meaning — the fake tool outputs and the stream
  each line goes to, the numeric values, the stage sequence of a Nightly. Each block sits between ``# frozen-contract: begin
  <name>`` and ``# frozen-contract: end <name>``; a pin module
  (tests/framework/unit/test_golden_results.py) holds the sha256 of every segment, so
  changing one fails a pin test until that pin module is edited as well.
- adapter: how today's device code is located, started and reached — the fake root
  layout, argv interpretation, the subprocess proxy, patches of the runner module, and
  how a device condition is encoded as the runner's exit code and reply (``stage_outcome``).
  Each block starts with ``# adapter: may change in Phases 4-7``; Phases 4 and 6 adapt
  only these blocks when the runner is replaced.
"""
from contextlib import ExitStack, contextmanager, redirect_stdout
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
from fone_testing.domains.networking.ethernet import operations as ethernet_operations
from fone_testing.execution.profiles import REQUIRED_PHASES
from fone_testing.execution.qualification import Suite
from fone_testing.infrastructure.transports import commands as commands_module
from fone_testing.platforms.linux.workloads import Workloads
from tests.framework.fakes import workload_agent
from tests.framework.fakes.local_dut import local_context, write_shims


# frozen-contract: begin fake-tools
TOOL_NAMES = ('stress-ng', 'memtester', 'fio', 'iperf3', 'sha256sum', 'dmesg', 'findmnt', 'lsblk')
# Every fake tool (and every selftest binary) is this source behind a ``#!<python>`` line.
# FONE_FAKE_ROOT names the harness root: tool-events.jsonl, dut-root/dmesg.txt and sd/.
TOOL_SOURCE = r'''
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(os.environ["FONE_FAKE_ROOT"])
NAME = Path(sys.argv[0]).name
ARGV = sys.argv[1:]
PRINTED = {"stdout": "", "stderr": ""}
UFS = {"source": "/dev/sda4", "fstype": "ext4", "target": "/",
       "uuid": "11111111-1111-1111-1111-111111111111", "id": 7, "fsroot": "/@linux"}
MEMTESTER = ("memtester version 4.7.1 (64-bit)\n"
             "got  16MB (16777216 bytes), trying mlock ...locked.\n"
             "Loop 1/1:\n"
             "  Stuck Address       : ok\n"
             "  Random Value        : ok\n"
             "  Compare XOR         : ok\n"
             "  Compare SUB         : ok\n"
             "  Compare MUL         : ok\n"
             "  Compare DIV         : ok\n"
             "  Compare OR          : ok\n"
             "  Compare AND         : ok\n"
             "  Sequential Increment: ok\n"
             "  Solid Bits          : testing 0\b\b\b\b\b\b\b\b\bok\n"
             "  Block Sequential    : ok\n"
             "  Checkerboard        : ok\n"
             "  Bit Spread          : ok\n"
             "  Bit Flip            : ok\n"
             "  Walking Ones        : ok\n"
             "  Walking Zeroes      : ok\n"
             "  8-bit Writes        : ok\n"
             "  16-bit Writes       : ok\n"
             "\n"
             "Done.\n")


def emit(text, stream="stdout"):
    PRINTED[stream] += text
    target = sys.stdout if stream == "stdout" else sys.stderr
    target.write(text)
    target.flush()


def option(name):
    for value in ARGV:
        if value.startswith(name + "="):
            return value[len(name) + 1:]
    return None


def following(name):
    return ARGV[ARGV.index(name) + 1]


def stress_ng():
    if "--cpu" in ARGV:
        emit("stress-ng: info:  [1] dispatching hogs: 8 cpu\n")
        emit("stress-ng: metrc: [1] cpu 1000 120.00 200.00 0.10 990.93 500.00\n", "stderr")
        return 0
    if "--vm" in ARGV:
        time.sleep(0.3)
        emit("stress-ng: info:  [1] dispatching hogs: 2 vm\n")
        return 0
    return 2


def memtester():
    emit(MEMTESTER)
    return 0


def fio():
    size = int(option("--size"))
    with Path(option("--filename")).open("wb") as data:
        data.truncate(size)
    document = {"jobs": [{"error": 0,
                          "write": {"io_bytes": size, "bw_bytes": 20971520},
                          "read": {"io_bytes": size, "bw_bytes": 31457280}}]}
    Path(option("--output")).write_text(json.dumps(document) + "\n")
    return 0


def iperf3():
    if "--server" not in ARGV:
        return 2
    document = {"start": {"test_start": {"duration": 60}},
                "end": {"sum_received": {"seconds": 60.0, "bytes": 7050000000, "bits_per_second": 940000000}}}
    emit(json.dumps(document) + "\n")
    return 0


def sha256sum():
    path = ARGV[-1]
    digest = hashlib.sha256()
    with open(path, "rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            digest.update(block)
    emit(digest.hexdigest() + "  " + path + "\n")
    return 0


def dmesg():
    emit((ROOT / "dut-root" / "dmesg.txt").read_text())
    return 0


def findmnt():
    target = os.path.realpath(following("--target"))
    sd = os.path.realpath(ROOT / "sd")
    if target == sd or target.startswith(sd + os.sep):
        mount = {"source": "/dev/mmcblk1p1", "fstype": "vfat", "target": target,
                 "uuid": "ABCD-1234", "id": 9, "fsroot": "/"}
    else:
        mount = UFS
    emit(json.dumps({"filesystems": [mount]}) + "\n")
    return 0


def lsblk():
    if "--inverse" not in ARGV:
        return 2
    source = ARGV[-1]
    if source == "/dev/sda4":
        disk = {"name": "/dev/sda", "type": "disk", "tran": "ufs"}
    elif source == "/dev/mmcblk1p1":
        disk = {"name": "/dev/mmcblk1", "type": "disk", "tran": None, "rm": True}
    else:
        return 32
    emit(json.dumps({"blockdevices": [{"name": source, "type": "part", "children": [disk]}]}) + "\n")
    return 0


def selftest():
    emit("TAP version 13\n1..1\nok 1 pin\n")
    return 0


TOOLS = {"stress-ng": stress_ng, "memtester": memtester, "fio": fio, "iperf3": iperf3,
         "sha256sum": sha256sum, "dmesg": dmesg, "findmnt": findmnt, "lsblk": lsblk}
code = TOOLS.get(NAME, selftest)()
with (ROOT / "tool-events.jsonl").open("a") as events:
    events.write(json.dumps({"tool": NAME, "argv": ARGV, "stdout": PRINTED["stdout"],
                             "stderr": PRINTED["stderr"], "returncode": code}) + "\n")
sys.exit(code)
'''
# frozen-contract: end fake-tools


# frozen-contract: begin host-iperf
# What the host ``iperf3 -c`` prints in both directions; satisfies check_iperf(minimum_seconds=59).
HOST_IPERF = {
    'start': {'test_start': {'duration': 60, 'num_streams': 2}},
    'end': {
        'sum_sent': {'seconds': 60.0, 'bytes': 7050000000, 'bits_per_second': 940000000, 'retransmits': 7},
        'sum_received': {'seconds': 60.0, 'bytes': 7050000000, 'bits_per_second': 940000000},
    },
}
# frozen-contract: end host-iperf


# frozen-contract: begin nightly-sequence
BOOT_BEFORE = 'golden-boot-before'
BOOT_AFTER = 'golden-boot-after'
DMESG_BOOT = ('[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x412fd050]\n'
              '[    1.000000] golden: userspace ready\n')
DMESG_EVENT = '[  100.000000] rk3x-i2c: SDA held low\n'
DMESG_AFTER_REBOOT = ('[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x412fd050]\n'
                      '[    1.000000] golden: userspace ready after the planned reboot\n')
THERMAL_ZONE = ('soc-thermal', 45000)
CPU_FREQUENCY_KHZ = 1800000
NETWORK_COUNTERS = {'rx_bytes': 1000000, 'rx_packets': 1000, 'rx_errors': 0, 'rx_dropped': 2,
                    'tx_bytes': 2000000, 'tx_packets': 2000, 'tx_errors': 0, 'tx_dropped': 0}
RX_DROPPED_DURING_LOAD = 3


def _storage_integrity(run):
    run.reference = run.dut.storage.integrity(size_mib=128, seconds=60, retain_reference=True)['reference']


# The ordered domain calls of a Nightly, in the phase order of tests/profiles/qualification.py.
NIGHTLY_SEQUENCE = (
    ('workload-baseline', lambda run: run.dut.workloads.baseline()),
    ('kernel-activity-during-load', lambda run: (run.kernel_event(DMESG_EVENT),
                                                 run.drop_packets('end0', RX_DROPPED_DURING_LOAD))),
    ('cpu-stress', lambda run: run.dut.compute.cpu(seconds=120)),
    ('memory-integrity', lambda run: run.dut.compute.memory(memory='16M', iterations=1, seconds=60)),
    ('ufs-file-integrity', _storage_integrity),
    ('removable-file-integrity', lambda run: run.dut.storage.removable_integrity(run.removable_mount)),
    ('ethernet-bidirectional', lambda run: run.dut.ethernet.transfer()),
    *(('kernel-selftests', lambda run, binary=binary: run.dut.compute.selftest(binary)) for binary in SELFTESTS),
    ('post-stress-health', lambda run: run.dut.workloads.health()),
    ('planned-reboot', lambda run: run.reboot(BOOT_AFTER, DMESG_AFTER_REBOOT)),
    ('ufs-after-reboot', lambda run: run.dut.storage.verify_after_reboot(run.reference, BOOT_AFTER)),
    ('health-after-reboot', lambda run: run.dut.workloads.health(expected_boot_id=BOOT_AFTER)),
)
# frozen-contract: end nightly-sequence


# adapter: may change in Phases 4-7
# How a device condition reaches the host today: the runner's exit code and the reply line it
# prints. The Phase 7 envelope changes only this table and stage_outcome below.
ABSENT_SD = {'status': 'missing_removable', 'error': 'No SD card is visible to the DUT'}
STAGE_CONDITIONS = {
    # The load monitor stopped the stage (the CPU reached its thermal limit).
    'monitoring-error': (1, {'status': 'error', 'error': 'Thermal limit reached',
                             'telemetry': {'error': 'Thermal limit reached'}}),
    # The stage found no removable card, and the runner reported it as a stage failure.
    'absent-sd': (1, ABSENT_SD),
    # The same reply, but the runner itself ended with an error of its own (exit 2).
    'absent-sd-with-runner-error': (2, ABSENT_SD),
    # The runner ended normally without completing the stage.
    'incomplete': (0, {'status': 'incomplete'}),
}


def stage_outcome(stage, condition, document=None):
    """What the host does with one stage on a device condition, through today's ``Workloads._stage``.

    ``condition`` is ``'pass'`` (the runner completed the stage and wrote ``document`` as its
    stage document) or a key of ``STAGE_CONDITIONS``. Returns what the host returns, or
    raises what it raises.
    """
    if condition == 'pass':
        returncode, reply = 0, document
    else:
        returncode, reply = STAGE_CONDITIONS[condition]
    response = SimpleNamespace(returncode=returncode, stdout=json.dumps(reply).encode())
    context = SimpleNamespace(remote='/var/tmp/fone-nightly-outcome', reporting=None,
                              shell=SimpleNamespace(run=lambda *args, **kwargs: response))
    return Workloads(context)._stage(stage)


# adapter: may change in Phases 4-7
RUNNER_FILE = Path(workload_agent.spec.origin)
runner = workload_agent.runner


def normalise(path):
    """``history/<stage>-<digits>/`` becomes ``history/<stage>-<n>/``."""
    return re.sub(r'history/([^/]+?)-[0-9]+/', r'history/\1-<n>/', path)


def _write_tool(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!' + sys.executable + '\n' + source)
    path.chmod(0o755)


def _write_root(root):
    """The fake DUT: dut-root (proc, sys, dmesg), remote (runner copy, tools), sd, output."""
    dut = root / 'dut-root'
    files = {
        'proc/sys/kernel/random/boot_id': BOOT_BEFORE,
        'proc/meminfo': 'MemTotal:       16318412 kB\nMemFree:        15000000 kB',
        'proc/cpuinfo': 'processor\t: 0\nBogoMIPS\t: 48.00',
        'proc/mounts': '/dev/sda4 / ext4 rw,relatime 0 0',
        'proc/cmdline': 'console=ttyS0,1500000 root=/dev/sda4 rw',
        'proc/uptime': '100.00 700.00',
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
    shutil.copyfile(RUNNER_FILE, remote / 'dut_runner.py')
    for name in TOOL_NAMES:
        _write_tool(remote / 'tools/bin' / name, TOOL_SOURCE)
    for relative in SELFTESTS:
        _write_tool(remote / 'tools/selftests' / relative, TOOL_SOURCE)
    (root / 'sd').mkdir()
    (root / 'output').mkdir()
    return dut, remote


class _Finished:
    """A background runner that already ran: alive at the first poll, then its exit code."""

    def __init__(self, argv, returncode):
        self.args, self.returncode, self.pid = argv, returncode, -1
        self._polled = False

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
        argv = list(argv)
        if argv[:2] != ['sh', '-c'] or len(argv) != 3:
            return None
        parts = shlex.split(argv[2])
        runner_path = str(self._golden.remote / 'dut_runner.py')
        for index in range(len(parts) - 1):
            if parts[index] == 'python3' and parts[index + 1] == runner_path:
                return parts[index + 2:]
        return None

    def run(self, argv, *args, **kwargs):
        runner_args = self._runner_args(argv)
        if runner_args is not None:
            returncode, stdout = self._golden.run_runner(runner_args)
            return subprocess.CompletedProcess(argv, returncode, stdout, None)
        if list(argv[:2]) == ['iperf3', '-c']:
            return subprocess.CompletedProcess(argv, 0, json.dumps(HOST_IPERF).encode(), None)
        return subprocess.run(argv, *args, **kwargs)

    def Popen(self, argv, *args, **kwargs):
        runner_args = self._runner_args(argv)
        if runner_args is None:
            return subprocess.Popen(argv, *args, **kwargs)
        returncode, stdout = self._golden.run_runner(runner_args)
        stream = kwargs.get('stdout')
        if stream is not None:
            stream.write(stdout)
            stream.flush()
        return _Finished(argv, returncode)


class _NoSleep:
    """The ``time`` module as the Ethernet domain sees it, without its server start-up wait."""

    def __getattr__(self, name):
        import time
        return getattr(time, name)

    @staticmethod
    def sleep(seconds):
        pass


class GoldenRun:
    def __init__(self, suite, root, dut_root, remote):
        self.suite, self.root, self.dut_root, self.remote = suite, root, dut_root, remote
        self.results = remote / 'results'
        self.output = suite.output
        self.removable_mount = str(root / 'sd')
        self.replies, self.stage_sequence = {}, []
        self.reference = None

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

    def run_runner(self, args):
        """Run the device runner in-process against the fake root; returns (exit code, stdout)."""
        saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        original_stat = os.stat

        def device_stat(path, *more, **options):
            if str(path).startswith('/dev/'):
                return os.stat_result((stat.S_IFBLK | 0o660, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            return original_stat(path, *more, **options)

        @contextmanager
        def pinned(verified):
            yield Path(verified['root'])

        captured = io.StringIO()
        environment = {'PATH': str(self.remote / 'tools/bin') + os.pathsep + os.environ.get('PATH', ''),
                       'FONE_FAKE_ROOT': str(self.root)}
        try:
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(runner, 'PROC', self.dut_root / 'proc'))
                stack.enter_context(mock.patch.object(runner, 'SYS', self.dut_root / 'sys'))
                stack.enter_context(mock.patch.dict(os.environ, environment))
                stack.enter_context(mock.patch.object(runner.os, 'stat', device_stat))
                stack.enter_context(mock.patch.object(runner, 'pin_removable_mount', pinned))
                stack.enter_context(redirect_stdout(captured))
                returncode = runner.main(list(args))
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)
        text = captured.getvalue()
        reply = json.loads(text.strip().splitlines()[-1])
        self.stage_sequence.append(reply['stage'])
        self.replies[reply['stage']] = reply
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


def run_golden_nightly(root):
    """Run every Nightly domain call on fake tools, then the real Suite.collect; returns a GoldenRun."""
    root = Path(root).resolve()
    dut_root, remote = _write_root(root)
    shims = write_shims(root / 'shims')
    suite = local_context(root / 'output', remote, shims, factory=Suite)
    golden = GoldenRun(suite, root, dut_root, remote)
    with mock.patch.object(commands_module, 'subprocess', _Subprocess(golden)), \
            mock.patch.object(ethernet_operations, 'time', _NoSleep()):
        for _title, action in NIGHTLY_SEQUENCE:
            action(golden)
        suite.remote_created = True
        suite.results = [{'name': name, 'status': 'passed', 'seconds': 0} for name in REQUIRED_PHASES]
        with mock.patch.dict(os.environ):
            os.environ.pop('FO_LOG_DIR', None)
            os.environ.pop('FO_LEASE', None)
            suite.collect()
    return golden
