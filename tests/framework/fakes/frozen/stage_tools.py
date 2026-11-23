"""Frozen: the fake device tools of the golden Nightly and the host iperf3 output (see the package docstring).

The fakes honour the flags that give a measurement its meaning, as the real tools do:
a run with the wrong flags prints output that changes a pinned value or fails its stage,
never the canned number.

- stress-ng ``--cpu`` prints its lines on stdout (as on the bench, B9) and one marker line on
  stderr. It prints its ``metrc:`` line only with ``--metrics-brief`` or
  ``--metrics``; the bogo-ops rate is 990.93 only for ``--cpu-method all`` with
  ``--verify``, and the real-time column is the ``--timeout``.
- memtester allocates the size of its first argument and runs the loops of its second.
- fio reads its file back (``read.io_bytes``) only with ``--verify=crc32c --do_verify=1``.
- the DUT iperf3 server prints JSON only with ``--json``.
- lsblk answers SD discovery with the UFS disk only: no SD card is visible.
- every tool event records when the tool started (``started_at``, UTC).
- stress-ng, memtester, fio and iperf3 answer ``--version`` with a version line and exit 0;
  their event carries ``"version": true``. fio exits 2 on an argv without its job options.
- the host iperf3 client prints JSON only with ``-J``; its duration is ``-t``, its rate and
  retransmits scale with ``-P``, and ``-R`` gives the reverse direction its own values.
"""
import json
import os
from pathlib import Path

from tests.framework.fakes.frozen.sudo_shim import SUDO_SHIM


TOOL_NAMES = ('stress-ng', 'memtester', 'fio', 'iperf3', 'sha256sum', 'dmesg', 'findmnt', 'lsblk')
# Every fake tool (and every selftest binary) is this source behind a ``#!<python>`` line.
# FONE_FAKE_ROOT names the harness root: tool-events.jsonl, dut-root/dmesg.txt and sd/.
TOOL_SOURCE = r'''
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import time

STARTED_AT = datetime.datetime.now(datetime.timezone.utc).isoformat()
ROOT = Path(os.environ["FONE_FAKE_ROOT"])
NAME = Path(sys.argv[0]).name
ARGV = sys.argv[1:]
PRINTED = {"stdout": "", "stderr": ""}
UFS = {"source": "/dev/sda4", "fstype": "ext4", "target": "/",
       "uuid": "11111111-1111-1111-1111-111111111111", "id": 7, "fsroot": "/@linux"}
MEMTESTER_CHECKS = ("Stuck Address       : ok", "Random Value        : ok", "Compare XOR         : ok",
                    "Compare SUB         : ok", "Compare MUL         : ok", "Compare DIV         : ok",
                    "Compare OR          : ok", "Compare AND         : ok", "Sequential Increment: ok",
                    "Solid Bits          : testing 0\b\b\b\b\b\b\b\b\bok", "Block Sequential    : ok",
                    "Checkerboard        : ok", "Bit Spread          : ok", "Bit Flip            : ok",
                    "Walking Ones        : ok", "Walking Zeroes      : ok", "8-bit Writes        : ok",
                    "16-bit Writes       : ok")
UNITS = {"B": 1, "K": 1024, "M": 1048576, "G": 1073741824}
# What each workload tool prints for --version (the tools preflight asks every one).
VERSIONS = {"stress-ng": "stress-ng, version 0.17.06 (gcc 12.2.0, aarch64 Linux 6.12.0)",
            "memtester": "memtester version 4.7.1 (64-bit)",
            "fio": "fio-3.36",
            "iperf3": "iperf 3.16 (cJSON 1.7.15)\nLinux golden 6.12.0 #1 SMP aarch64\n"
                      "Optional features available: CPU affinity setting, IPv6 flow label, TCP congestion algorithm"}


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
    return ARGV[ARGV.index(name) + 1] if name in ARGV[:-1] else None


def stress_ng():
    if "--cpu" in ARGV:
        emit("stress-ng: info:  [1] dispatching hogs: 8 cpu\n")
        if "--metrics-brief" in ARGV or "--metrics" in ARGV:
            seconds = float((following("--timeout") or "0s").rstrip("s"))
            # The verified mix of all methods; one method or an unverified run gives another rate.
            rate = 990.93 if following("--cpu-method") == "all" and "--verify" in ARGV else 1234.56
            # Like the real tool (bench B9), every stress-ng line goes to stdout.
            emit(f"stress-ng: metrc: [1] cpu 1000 {seconds:.2f} 200.00 0.10 {rate:.2f} 500.00\n")
        # Not a real stress-ng line: a stderr-only marker, so a pin can see that the tool log
        # keeps both streams (INV-08).
        emit("stress-ng: golden: stderr marker\n", "stderr")
        return 0
    if "--vm" in ARGV:
        time.sleep(0.3)
        emit("stress-ng: info:  [1] dispatching hogs: 2 vm\n")
        return 0
    return 2


def memtester():
    if len(ARGV) != 2 or not ARGV[1].isdigit():
        emit("usage: memtester [-p physaddrbase [-d device]] <mem>[B|K|M|G] [loops]\n", "stderr")
        return 1
    size, loops = ARGV[0], int(ARGV[1])
    count = int(size[:-1]) * UNITS[size[-1]] if size[-1] in UNITS else int(size) * UNITS["M"]
    emit("memtester version 4.7.1 (64-bit)\n")
    emit(f"got  {count // UNITS['M']}MB ({count} bytes), trying mlock ...locked.\n")
    for loop in range(1, loops + 1):
        emit(f"Loop {loop}/{loops}:\n" + "".join("  " + check + "\n" for check in MEMTESTER_CHECKS) + "\n")
    emit("Done.\n")
    return 0


def fio():
    if None in (option("--size"), option("--filename"), option("--output")):
        emit("fio: no job given (--size, --filename and --output are required)\n", "stderr")
        return 2
    size = int(option("--size"))
    with Path(option("--filename")).open("wb") as data:
        data.truncate(size)
    # Without the verify pass fio only writes: nothing is read back.
    verified = option("--verify") == "crc32c" and option("--do_verify") == "1"
    document = {"jobs": [{"error": 0,
                          "write": {"io_bytes": size, "bw_bytes": 20971520},
                          "read": {"io_bytes": size if verified else 0, "bw_bytes": 31457280 if verified else 0}}]}
    Path(option("--output")).write_text(json.dumps(document) + "\n")
    return 0


def iperf3():
    if "--server" not in ARGV:
        return 2
    if "--json" not in ARGV:
        emit("-----------------------------------------------------------\nServer listening on 5207\n")
        return 0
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
    if ARGV == ["--json", "--paths", "--output", "NAME,TYPE,FSTYPE,MOUNTPOINTS"]:
        # SD discovery: only the UFS disk, so no SD card is visible.
        ufs = {"name": "/dev/sda", "type": "disk", "fstype": None, "mountpoints": [None],
               "children": [{"name": "/dev/sda4", "type": "part", "fstype": "ext4", "mountpoints": ["/"]}]}
        emit(json.dumps({"blockdevices": [ufs]}) + "\n")
        return 0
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
VERSION = ARGV == ["--version"] and NAME in VERSIONS
if VERSION:
    emit(VERSIONS[NAME] + "\n")
    code = 0
else:
    code = TOOLS.get(NAME, selftest)()
event = {"tool": NAME, "argv": ARGV, "stdout": PRINTED["stdout"], "stderr": PRINTED["stderr"], "returncode": code,
         "started_at": STARTED_AT}
if VERSION:
    event["version"] = True
with (ROOT / "tool-events.jsonl").open("a") as events:
    events.write(json.dumps(event) + "\n")
sys.exit(code)
'''

# The host iperf3 client: per-stream rate (bit/s) and retransmits of each direction.
HOST_IPERF_PER_STREAM = {'forward': (470000000, 4), 'reverse': (465000000, 6)}


def host_iperf(argv):
    """``(exit code, stdout bytes)`` of the host ``iperf3`` client run with ``argv``.

    With today's argv (``-t 60 -J -P 2``) forward gives 940 Mbit/s and 8 retransmits,
    reverse (``-R``) 930 Mbit/s and 12; both satisfy check_iperf(minimum_seconds=59).
    """
    argv = list(argv)

    def value(flag, default):
        return argv[argv.index(flag) + 1] if flag in argv[:-1] else default

    if argv[:2] != ['iperf3', '-c']:
        return 1, b'iperf3: parameter error - must either be a client (-c) or server (-s)\n'
    if '-J' not in argv and '--json' not in argv:
        return 0, b'[SUM]   0.00-60.00  sec  6.57 GBytes   940 Mbits/sec                  receiver\n'
    seconds, streams = int(value('-t', '10')), int(value('-P', '1'))
    reverse = '-R' in argv
    rate, retransmits = HOST_IPERF_PER_STREAM['reverse' if reverse else 'forward']
    bits = rate * streams
    total = bits * seconds // 8
    document = {
        'start': {'test_start': {'duration': seconds, 'num_streams': streams, 'reverse': int(reverse)}},
        'end': {
            'sum_sent': {'seconds': float(seconds), 'bytes': total, 'bits_per_second': bits,
                         'retransmits': retransmits * streams},
            'sum_received': {'seconds': float(seconds), 'bytes': total, 'bits_per_second': bits},
        },
    }
    return 0, json.dumps(document).encode()


def unfrozen_fakes(root):
    """What under ``root`` is not the frozen fakes: [] when the golden run used exactly these sources.

    Every executable file must be the fake ``sudo`` (byte for byte ``SUDO_SHIM``) or a fake
    tool (one ``#!`` line, then byte for byte ``TOOL_SOURCE``), and every tool recorded in
    ``tool-events.jsonl`` must be one of those verified files. An adapter that writes a
    rewritten source, or runs a tool that is not one, is reported.
    An adapter's own executables (shims, an interpreter fake) must therefore live outside ``root``.
    """
    root = Path(root)
    problems, verified = [], set()
    for path in sorted(root.rglob('*')):
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        data = path.read_bytes()
        if path.name == 'sudo':
            frozen = data == SUDO_SHIM.encode()
        else:
            first, _, body = data.partition(b'\n')
            frozen = first.startswith(b'#!') and body == TOOL_SOURCE.encode()
        if frozen:
            verified.add(path.name)
        else:
            problems.append('not a frozen fake: ' + str(path.relative_to(root)))
    events = root / 'tool-events.jsonl'
    ran = {json.loads(line)['tool'] for line in events.read_text().splitlines() if line.strip()} if events.exists() else set()
    problems += sorted('ran without a frozen fake: ' + name for name in ran - verified)
    if not ran or 'sudo' not in verified:
        problems.append('no tool event or no frozen sudo shim: the check would be vacuous')
    return problems
