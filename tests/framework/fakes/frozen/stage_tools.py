"""Frozen: the fake device tools of the golden Nightly and the host iperf3 output (see the package docstring)."""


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


# What the host ``iperf3 -c`` prints in both directions; satisfies check_iperf(minimum_seconds=59).
HOST_IPERF = {
    'start': {'test_start': {'duration': 60, 'num_streams': 2}},
    'end': {
        'sum_sent': {'seconds': 60.0, 'bytes': 7050000000, 'bits_per_second': 940000000, 'retransmits': 7},
        'sum_received': {'seconds': 60.0, 'bytes': 7050000000, 'bits_per_second': 940000000},
    },
}
