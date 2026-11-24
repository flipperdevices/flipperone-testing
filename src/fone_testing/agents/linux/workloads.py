#!/usr/bin/env python3
"""Bounded, standalone Linux checks for an already prepared Flipper One DUT.

The controller copies this file to the DUT and collects the output directory.
No installation, firmware changes, reboot, or device configuration is performed.
"""

import argparse
from contextlib import ExitStack, contextmanager
import csv
import datetime as dt
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time


PROC = Path("/proc")
SYS = Path("/sys")
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
NETWORK_COUNTERS = tuple(f"{direction}_{counter}" for direction in ("rx", "tx")
                         for counter in ("bytes", "packets", "errors", "dropped"))
MEMTESTER_CHECKS = (
    "Stuck Address", "Random Value", "Compare XOR", "Compare SUB", "Compare MUL",
    "Compare DIV", "Compare OR", "Compare AND", "Sequential Increment", "Solid Bits",
    "Block Sequential", "Checkerboard", "Bit Spread", "Bit Flip", "Walking Ones",
    "Walking Zeroes", "8-bit Writes", "16-bit Writes",
)
STORAGE_REFERENCE = ".storage-reference.bin"
# The launcher's own bound on any plan, whatever the host asks: four times the longest
# plan of this phase (cpu, 150 s) and above the 300 s per-binary selftest bound, so a
# mistaken ten-hour plan cannot run.
HARD_CEILING_SECONDS = 600
MAX_PLAN_BYTES = 65536
MAX_COMMANDS = 8
MAX_ARGUMENT_CHARACTERS = 4096
# Across all logs returned in one reply (a 60 s two-stream iperf3 server log is 43.2 kB).
OUTPUT_LIMIT_BYTES = 262144
# Telemetry period of a monitored stage; a module constant so tests can shorten it.
SAMPLE_SECONDS = 5
# Stages with their own subcommands, statuses and rotation rules; launch never runs them.
RESERVED_STAGES = ("baseline", "final-check", "storage", "storage-removable", "storage-after-reboot",
                   "selftests", "collect")
STAGE_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
# A plain file name directly in the output directory: no separator, no leading dot.
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
HOST_VERDICT = re.compile(r"[a-z0-9-]{1,32}")
PLAN_KEYS = {"monitored", "budget_seconds", "max_temp_mc", "host_verdict", "commands"}
# Set by the signal handlers, turned into an interrupted stage by run_command's loop. A
# handler that raised could abort a group kill when a second signal arrived meanwhile.
STOP = threading.Event()
STOP_SIGNALS = []
# The SSH channel: the controller is gone when the reader of this descriptor is.
LEASE_FD = 1
lease_armed = False
COMMAND_KEYS = {"argv", "log", "timeout_seconds", "result", "env", "unset_env", "cwd", "return_output"}
# Explicit kernel fault signatures; ordinary words such as error/failed/warning
# are deliberately not a blanket failure rule.
KERNEL_EVENTS = (
    ("panic", re.compile(r"\bKernel panic\b", re.I)),
    ("oops", re.compile(r"\b(?:Oops:|Internal error: Oops|BUG:|Unable to handle kernel (?:paging request|NULL pointer))", re.I)),
    ("atomic_context", re.compile(r"\b(?:scheduling while atomic|sleeping function called from invalid context)\b", re.I)),
    ("oom", re.compile(r"\b(?:Out of memory:|oom-kill:|Memory cgroup out of memory:|Killed process \d+ .*total-vm:)", re.I)),
    ("lockup", re.compile(r"\b(?:watchdog: BUG: soft lockup|watchdog: Watchdog detected hard LOCKUP|rcu: .*stall)", re.I)),
    ("storage_io", re.compile(r"\b(?:I/O error, dev |Buffer I/O error on dev |blk_update_request: I/O error|BTRFS (?:error|critical)|EXT4-fs error)", re.I)),
    ("ufs", re.compile(r"\b(?:ufshcd|ufs(?:hci)?)[^\n]*(?:fatal error|device reset failed|host reset failed|UIC error|command timed out)", re.I)),
    ("network_watchdog", re.compile(r"\bNETDEV WATCHDOG\b", re.I)),
    ("usb_host", re.compile(r"\bxhci[^\n]*(?:host controller not responding|HC died|host controller died)", re.I)),
)


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace").strip()


def boot_id():
    return read_text(PROC / "sys/kernel/random/boot_id")


def network_counters():
    """Read counters without resetting them or imposing link-quality thresholds."""
    interfaces = {}
    for interface in sorted((SYS / "class/net").glob("*")):
        values = {}
        for counter in NETWORK_COUNTERS:
            try:
                values[counter] = int(read_text(interface / "statistics" / counter))
            except (OSError, ValueError):
                values[counter] = None
        interfaces[interface.name] = values
    return interfaces


def network_counter_report(before, after, same_boot):
    report = {"snapshot": after, "delta": None, "reset_counters": [],
              "scope": "since_baseline" if same_boot else "whole_expected_boot"}
    if not same_boot:
        return report
    report["delta"] = {}
    report["appeared_interfaces"] = sorted(set(after) - set(before))
    report["disappeared_interfaces"] = sorted(set(before) - set(after))
    for interface in sorted(set(before) | set(after)):
        values = {}
        for counter in NETWORK_COUNTERS:
            old = before.get(interface, {}).get(counter)
            new = after.get(interface, {}).get(counter)
            values[counter] = None
            if isinstance(old, int) and isinstance(new, int):
                if new >= old:
                    values[counter] = new - old
                else:
                    report["reset_counters"].append(f"{interface}:{counter}")
        report["delta"][interface] = values
    return report


def usb_inventory():
    """Enumerate sysfs USB devices, recording absent optional attributes."""
    directory = SYS / "bus/usb/devices"
    devices = []
    for device in sorted(directory.glob("*")):
        # Interfaces such as 1-1:1.0 have no vendor/product IDs; retain the
        # parent USB device and root hubs, not duplicate interface records.
        if ":" in device.name:
            continue
        item = {"sysfs_name": device.name}
        for field in ("idVendor", "idProduct", "product", "busnum", "devnum", "speed"):
            try:
                item[field] = read_text(device / field)
            except OSError:
                item[field] = None
        devices.append(item)
    return {"available": directory.is_dir(), "devices": devices}


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


class StageFailure(Exception):
    def __init__(self, message, status="error"):
        super().__init__(message)
        self.status = status


class PlanRefused(StageFailure):
    """A command plan the launcher will not run: nothing is written and nothing started."""

    def __init__(self, message):
        super().__init__(message, "refused")


def terminate_group(process, grace=2.0):
    """Terminate descendants too, including children left by an exited leader."""
    def send(sig):
        for retry in (False, True):
            try:
                os.killpg(process.pid, sig)
                return True
            except ProcessLookupError:
                return False
            except PermissionError as error:
                # Darwin skips zombies when signalling a group and can return
                # EPERM for a group containing only our unreaped child. Reap it
                # and retry once; real permission failures must still propagate.
                if retry or sys.platform != 'darwin':
                    raise
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    raise error from None

    if send(signal.SIGTERM):
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            process.poll()
            if not send(0):
                break
            time.sleep(0.05)
        send(signal.SIGKILL)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired as exc:
        raise StageFailure("Child process did not terminate after SIGKILL") from exc


def stop_requested(signum, _frame):
    """Signal handler: only records the request, so it cannot interrupt a cleanup."""
    if not STOP.is_set():
        STOP_SIGNALS.append(signum)
        STOP.set()


def stdout_kind():
    try:
        mode = os.fstat(LEASE_FD).st_mode
    except OSError:
        return "other"
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISREG(mode):
        return "file"
    return "tty" if os.isatty(LEASE_FD) else "other"


def reader_gone():
    """True once nobody reads the armed lease descriptor any more (the SSH client died).

    sshd sends the remote command no signal when the client goes; the pipe or socket on
    fd 1 is the only sign. Linux reports POLLERR, macOS POLLHUP, both only with POLLOUT
    registered. A regular file or a terminal never trips it.
    """
    if not lease_armed or stdout_kind() not in ("fifo", "socket"):
        return False
    poller = select.poll()
    poller.register(LEASE_FD, select.POLLOUT)
    return any(events & (select.POLLERR | select.POLLHUP | select.POLLNVAL) for _, events in poller.poll(0))


def check_stop(*, lease=True):
    if STOP.is_set():
        raise StageFailure(f"Runner interrupted by signal {next(iter(STOP_SIGNALS), '?')}", "interrupted")
    if lease and reader_gone():
        raise StageFailure("Controller connection lost: the stdout reader is gone", "interrupted")


class Monitor:
    def __init__(self, output, stage, expected_boot_id, max_temp_mc=None):
        self.output = Path(output)
        self.stage = stage
        self.expected = expected_boot_id
        self.max_temp_mc = max_temp_mc
        self.error = None
        self.samples = 0
        self.maximum_mc = None
        self.stop = threading.Event()
        self.thread = None

    def sample(self):
        if boot_id() != self.expected:
            raise StageFailure("DUT boot_id changed during the stage")
        rows = []
        when = timestamp()
        thermal_failure = None
        thermal_count = 0
        for zone in sorted((SYS / "class/thermal").glob("thermal_zone*")):
            value = int(read_text(zone / "temp"))
            name = read_text(zone / "type")
            rows.append((when, self.stage, "temperature", zone.name + ":" + name, value, "mC"))
            thermal_count += 1
            self.maximum_mc = value if self.maximum_mc is None else max(self.maximum_mc, value)
            if self.max_temp_mc is not None and value >= self.max_temp_mc:
                thermal_failure = f"Thermal limit reached: {name}={value} mC >= {self.max_temp_mc} mC"
        for policy in sorted((SYS / "devices/system/cpu/cpufreq").glob("policy*")):
            frequency = policy / "scaling_cur_freq"
            if frequency.exists():
                rows.append((when, self.stage, "cpu_frequency", policy.name, int(read_text(frequency)), "kHz"))
        with (self.output / "telemetry.csv").open("a", newline="") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0, os.SEEK_END)
            writer = csv.writer(handle)
            if handle.tell() == 0:
                writer.writerow(("timestamp_utc", "stage", "kind", "sensor", "value", "unit"))
            writer.writerows(rows)
        self.samples += 1
        if not thermal_count:
            raise StageFailure("No thermal sensors are available for load monitoring", "missing_dependency")
        if thermal_failure:
            raise StageFailure(thermal_failure)

    def _loop(self):
        while not self.stop.wait(SAMPLE_SECONDS):
            try:
                self.sample()
            except (OSError, ValueError, StageFailure) as exc:
                self.error = str(exc)
                return

    def __enter__(self):
        try:
            self.sample()
        except (OSError, ValueError, StageFailure) as exc:
            self.error = str(exc)
            raise
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *unused):
        self.stop.set()
        self.thread.join(timeout=6)
        if not self.error:
            try:
                self.sample()
            except (OSError, ValueError, StageFailure) as exc:
                self.error = str(exc)


def run_command(argv, timeout, logfile, monitor=None, env=None, cwd=None, *, unset_env=()):
    """No shell; every command owns a process group and has a wall clock bound."""
    if not shutil.which(argv[0]):
        raise StageFailure(f"Required executable is missing: {argv[0]}", "missing_dependency")
    if unset_env:
        env = dict(env or os.environ)
        for name in unset_env:
            env.pop(name, None)
    check_stop()
    started = time.monotonic()
    process = None
    result = {"argv": list(argv), "started_at": timestamp(), "timeout_seconds": timeout}
    try:
        with Path(logfile).open("w") as log:
            process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True, env=env, cwd=cwd)
            while process.poll() is None:
                check_stop()
                if monitor is not None and monitor.error:
                    raise StageFailure(monitor.error)
                if time.monotonic() - started >= timeout:
                    raise StageFailure(f"Command exceeded {timeout} seconds: {argv[0]}", "timeout")
                time.sleep(0.1)
            result["returncode"] = process.returncode
    finally:
        if process is not None:
            terminate_group(process)
        result["duration_seconds"] = round(time.monotonic() - started, 3)
    if result["returncode"] != 0:
        raise StageFailure(f"Command exited {result['returncode']}: {argv[0]}; see {Path(logfile).name}")
    return result


def kernel_events(text):
    return [{"kind": kind, "line": line}
            for line in text.splitlines() for kind, pattern in KERNEL_EVENTS
            if pattern.search(line)]


def new_dmesg_lines(before, after):
    """Require a complete baseline suffix; lost continuity must not pass silently."""
    previous = before.splitlines()
    current = after.splitlines()
    if not previous:
        return after
    anchor = previous[-min(32, len(previous)):]
    for index in range(len(current) - len(anchor), -1, -1):
        if current[index:index + len(anchor)] == anchor:
            return "\n".join(current[index + len(anchor):])
    raise StageFailure("Kernel log continuity lost: baseline suffix is no longer in dmesg")


def command_json(argv, logfile):
    run_command(argv, 15, logfile)
    try:
        return json.loads(Path(logfile).read_text())
    except (ValueError, OSError) as exc:
        raise StageFailure(f"Invalid JSON from {argv[0]}") from exc


def is_ufs_driver(block_name):
    block = SYS / "class/block" / block_name / "device"
    if not block.exists():
        return False
    device = block.resolve()
    for ancestor in (device, *device.parents):
        driver = ancestor / "driver"
        if driver.is_symlink() and "ufshcd" in driver.resolve().name.lower():
            return True
    return False


@contextmanager
def removable_storage_root(selected, output):
    """Use the explicit mount or one unambiguous SD filesystem, without formatting."""
    if selected is not None:
        yield selected
        return
    with tempfile.TemporaryDirectory(prefix='fone-sd-discovery-') as temporary:
        data = command_json(['lsblk', '--json', '--paths', '--output', 'NAME,TYPE,FSTYPE,MOUNTPOINTS'],
                            Path(temporary) / 'discovery.log')
    filesystems = []
    cards = 0
    def visit(node):
        if node.get('fstype') in {'vfat', 'exfat', 'ext4', 'xfs', 'btrfs'}:
            filesystems.append(node)
        for child in node.get('children', []):
            visit(child)
    for disk in data.get('blockdevices', []):
        card = SYS / 'class/block' / Path(disk.get('name', '')).name / 'device/type'
        if disk.get('type') == 'disk' and card.is_file() and read_text(card) == 'SD':
            cards += 1
            visit(disk)
    if not cards:
        raise StageFailure('No SD card is visible to the DUT; removable storage verification is unavailable',
                           'missing_removable')
    if len(filesystems) != 1:
        raise StageFailure('Expected one SD-card filesystem; found ' + str(len(filesystems))
                           + '. Connect a prepared SD card or set FONE_NIGHTLY_REMOVABLE_MOUNT')
    selected = filesystems[0]
    mounts = [name for name in selected.get('mountpoints', []) if name]
    if len(mounts) == 1:
        if Path(mounts[0]) == Path('/'):
            raise StageFailure('The running root filesystem cannot be selected as removable test storage')
        yield Path(mounts[0])
        return
    if mounts:
        raise StageFailure('SD filesystem has ambiguous mounts; select FONE_NIGHTLY_REMOVABLE_MOUNT')
    # The caller uses a private mount namespace. This mount is never published to the DUT desktop.
    if os.readlink('/proc/self/ns/mnt') == os.readlink('/proc/1/ns/mnt'):
        raise StageFailure('Automatic SD mounting requires a private mount namespace')
    with tempfile.TemporaryDirectory(prefix='fone-nightly-sd-') as temporary:
        target = Path(temporary)
        run_command(['mount', '-o', 'rw,nosuid,nodev,noexec', '--', selected['name'], str(target)],
                    15, Path(output) / 'storage-removable-mount.log')
        try:
            yield target
        finally:
            run_command(['umount', '--', str(target)], 15, Path(output) / 'storage-removable-unmount.log')


def verify_ufs_storage(storage_root, output):
    return verify_storage(storage_root, output)


def storage_mount(path, output, stage):
    data = command_json(
        ["findmnt", "--json", "--target", str(path), "--output", "SOURCE,FSTYPE,TARGET,UUID,ID,FSROOT"],
        Path(output) / f"{stage}-findmnt.log")
    mounts = data.get("filesystems", [])
    if len(mounts) != 1:
        raise StageFailure("Cannot determine an unambiguous storage filesystem")
    return mounts[0]


def verify_storage(storage_root, output, *, removable=False):
    storage_root = Path(storage_root).resolve(strict=True)
    if not storage_root.is_dir():
        raise StageFailure("Storage test root must be an existing directory")
    prefix = "storage-removable" if removable else "storage"
    mount = storage_mount(storage_root, output, prefix)
    supported = {"ext4", "xfs", "btrfs"}
    if removable:
        if mount.get("target") != str(storage_root):
            raise StageFailure("Selected removable storage must be a mounted filesystem")
        supported.update(("vfat", "exfat"))
    if mount.get("fstype") not in supported:
        raise StageFailure(f"Unsupported storage filesystem: {mount.get('fstype')}")
    sources = [str(mount.get("source", "")).split("[", 1)[0]]
    if mount["fstype"] == "btrfs":
        uuid = str(mount.get("uuid", ""))
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):
            raise StageFailure("Cannot verify btrfs filesystem UUID")
        devices = SYS / "fs/btrfs" / uuid / "devices"
        if not devices.is_dir():
            raise StageFailure("Cannot verify all btrfs backing devices through sysfs")
        sources = ["/dev/" + entry.resolve().name for entry in devices.iterdir()]
        if not sources:
            raise StageFailure("btrfs backing device list is empty")
        for missing in (devices.parent / "devinfo").glob("*/missing"):
            if read_text(missing) != "0":
                raise StageFailure("Refusing fio on a degraded btrfs filesystem with missing devices")
    verified = []
    for index, source in enumerate(sources):
        if not source.startswith("/dev/") or not stat.S_ISBLK(os.stat(source).st_mode):
            raise StageFailure(f"Storage source is not a block device: {source}")
        columns = "NAME,TYPE,TRAN,RM" if removable else "NAME,TYPE,TRAN"
        data = command_json(["lsblk", "--json", "--inverse", "--paths", "--output", columns, source],
                            Path(output) / f"{prefix}-lsblk-{index}.log")
        disks = []
        pending = list(data.get("blockdevices", []))
        while pending:
            block = pending.pop()
            pending.extend(block.get("children", []))
            if block.get("type") == "disk":
                disks.append(block)
        if not disks:
            raise StageFailure(f"No physical backing disk found for {source}")
        for disk in disks:
            name = Path(disk.get("name", "")).name
            if removable:
                card_type = SYS / "class/block" / name / "device/type"
                is_sd = name.startswith("mmcblk") and card_type.is_file() and read_text(card_type) == "SD"
                if disk.get("rm") not in (True, "1") and disk.get("tran") != "usb" and not is_sd:
                    raise StageFailure(f"Storage is not verified removable: {disk.get('name')}")
            elif disk.get("tran") != "ufs" and not is_ufs_driver(name):
                raise StageFailure(f"Storage is not verified UFS: {disk.get('name')}")
            verified.append(disk["name"])
    key = "removable_disks" if removable else "ufs_disks"
    return {"root": str(storage_root), "mount": mount, key: sorted(set(verified))}


@contextmanager
def pin_removable_mount(verified):
    fd = os.open(verified["root"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        proc = PROC / str(os.getpid())
        info = read_text(proc / "fdinfo" / str(fd))
        mount_id = re.search(r"^mnt_id:\s*(\d+)$", info, re.M)
        if not mount_id or mount_id[1] != str(verified["mount"].get("id")):
            raise StageFailure("Selected removable mount changed before the write/read check")
        # Keep the verified mount open for scratch creation, fio and cleanup.
        yield proc / "fd" / str(fd)
    finally:
        os.close(fd)


def storage_checksum(path, output, stage, timeout, monitor=None):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise StageFailure("Storage reference must be a regular file")
    log = output / f"{stage}-sha256.log"
    run_command(["sha256sum", "--", str(path)], timeout, log, monitor)
    digest = read_text(log).partition(" ")[0]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise StageFailure("sha256sum did not report a SHA-256 checksum")
    return digest


def storage_file_identity(mount, inode):
    uuid, fsroot = mount.get("uuid"), mount.get("fsroot")
    if not uuid or not fsroot:
        raise StageFailure("Cannot identify the storage reference filesystem and its mounted root")
    return {"filesystem_uuid": uuid, "filesystem_root": fsroot, "inode": inode}


def storage_after_reboot(args):
    current_boot = boot_id()
    if current_boot != args.expected_boot_id:
        raise StageFailure(f"Expected boot {args.expected_boot_id}, found {current_boot}")
    reference = args.output / STORAGE_REFERENCE
    reference_stat = reference.lstat()
    if reference_stat.st_size != args.size_mib * 1024 * 1024:
        raise StageFailure("Storage reference size changed after reboot")
    mount = storage_mount(reference, args.output, args.stage)
    identity = storage_file_identity(mount, reference_stat.st_ino)
    expected = {"filesystem_uuid": args.expected_uuid, "filesystem_root": args.expected_fsroot,
                "inode": args.expected_inode}
    if identity != expected:
        raise StageFailure(f"Storage reference identity changed after reboot: expected {expected}, found {identity}")
    actual = storage_checksum(reference, args.output, args.stage, args.timeout)
    evidence = {"path": str(reference), "boot_id": current_boot,
                "expected_sha256": args.expected_sha256, "sha256": actual, **identity}
    write_json(args.output / "storage-after-reboot-checksum.json", evidence)
    if actual != args.expected_sha256:
        raise StageFailure(f"Storage reference SHA-256 changed after reboot: "
                           f"expected {args.expected_sha256}, found {actual}")
    return evidence


def validate_fio_result(path, expected_bytes):
    try:
        data = json.loads(Path(path).read_text())
    except (ValueError, OSError) as exc:
        raise StageFailure("fio did not produce valid JSON") from exc
    jobs = data.get("jobs", [])
    if len(jobs) != 1:
        raise StageFailure("fio must report exactly one completed verification job")
    job = jobs[0]
    if job.get("error") != 0:
        raise StageFailure(f"fio verification reported error {job.get('error')}")
    written = job.get("write", {}).get("io_bytes", 0)
    verified = job.get("read", {}).get("io_bytes", 0)
    if written < expected_bytes or verified < expected_bytes:
        raise StageFailure(f"fio verification incomplete: wrote {written}, read {verified}, expected {expected_bytes}")
    return {"written_bytes": written, "verified_bytes": verified, "job": job}


def validate_memtester_result(path, expected_bytes):
    """Require a complete, unmasked pass, including the requested allocation."""
    text = Path(path).read_text(errors="replace")
    allocations = re.findall(r"got\s+\d+MB\s+\((\d+) bytes\)", text)
    if not allocations or int(allocations[-1]) != expected_bytes:
        raise StageFailure("memtester did not allocate the complete requested memory")
    if not re.search(r"^Loop 1/1:\s*$", text, re.M) or not re.search(r"^Done\.\s*$", text, re.M):
        raise StageFailure("memtester did not complete its full pass")
    # Some tests print progress/backspaces before their final 'ok'. Keep the
    # result's name and terminal status rather than accepting a count alone.
    checks = re.findall(r"^\s*([A-Za-z0-9][A-Za-z0-9 -]+?)\s*:[^\n]*\bok\s*$", text, re.M)
    if sorted(checks) != sorted(MEMTESTER_CHECKS):
        raise StageFailure("memtester did not complete all required integrity checks")
    return {"allocated_bytes": expected_bytes, "iterations": 1, "checks": checks}


def baseline(args):
    output = args.output
    saved = output / "baseline.json"
    if saved.exists():
        if not args.replace:
            raise StageFailure("Baseline already exists; use baseline --replace after an intentional reboot")
        history = output / "history" / str(time.time_ns())
        history.mkdir(parents=True)
        for name in ("baseline.json", "baseline-dmesg.log", "baseline-sysinfo.json", "baseline-kernel-events.json"):
            if (output / name).exists():
                shutil.copy2(output / name, history / name)
    identity = boot_id()
    pending_log = output / "baseline-dmesg.pending.log"
    run_command(["dmesg", "--raw", "--time-format=raw"], 15, pending_log)
    info = {"boot_id": identity, "captured_at": timestamp(), "uname": list(os.uname()),
            "network_counters": network_counters(), "usb_inventory": usb_inventory()}
    for name in ("meminfo", "cpuinfo", "mounts", "cmdline", "uptime"):
        (output / f"baseline-{name}.log").write_text(read_text(PROC / name) + "\n")
    for name, path in (("os_release", Path("/etc/os-release")),
                       ("device_tree_model", SYS / "firmware/devicetree/base/model")):
        info[name] = read_text(path).replace("\x00", " ") if path.exists() else None
    info["existing_kernel_events"] = kernel_events(read_text(pending_log))
    write_json(output / "baseline-kernel-events.json", info["existing_kernel_events"])
    # The baseline is captured immediately after installing the candidate.
    # A fault during that boot invalidates the candidate even if userspace
    # recovered enough to run this collector. Keep the evidence before failing.
    if info["existing_kernel_events"]:
        write_json(output / "baseline-sysinfo.json", info)
        pending_log.replace(output / "baseline-dmesg.log")
        raise StageFailure(f"Baseline contains {len(info['existing_kernel_events'])} kernel fault signatures; "
                           "see baseline-kernel-events.json")
    monitor = Monitor(output, "baseline", identity, args.max_temp_mc)
    monitor.sample()
    info["temperature_max_mc"] = monitor.maximum_mc
    write_json(output / "baseline-sysinfo.json", info)
    pending_log.replace(output / "baseline-dmesg.log")
    return info


def load_baseline(output):
    try:
        value = json.loads((Path(output) / "baseline.json").read_text())
        if value.get("status") != "pass" or not value.get("boot_id"):
            raise ValueError("Baseline did not pass")
        return value
    except (OSError, ValueError) as exc:
        raise StageFailure("A successful baseline stage is required") from exc


def workload(args, monitor, *, reference_path=None):
    output = args.output
    log = output / (args.stage + ".log")
    if args.stage == "memory":
        deadline = time.monotonic() + args.timeout
        # --vm-bytes is shared across workers: two workers use 256 MiB each.
        stress = run_command(["stress-ng", "--vm", "2", "--vm-bytes", "512M",
                              "--vm-keep", "--vm-method", "all", "--verify", "--abort",
                              "--timeout", "45s", "--metrics-brief"],
                             min(args.timeout, 50), output / "memory-stress.log", monitor)
        write_json(output / "memory-stress.json", stress)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise StageFailure("Memory stage exhausted its budget before the integrity pass", "timeout")
        env = dict(os.environ)
        # A caller's mask must not silently reduce the mandatory integrity pass.
        env.pop("MEMTESTER_TEST_MASK", None)
        result = run_command(["memtester", args.memory, str(args.iterations)], remaining, log, monitor, env=env)
        integrity = validate_memtester_result(log, 16 * 1024 * 1024)
        if time.monotonic() > deadline:
            raise StageFailure("Memory stage exceeded its complete-pass budget", "timeout")
        return {**result, "vm_stress": stress, "integrity": integrity,
                "budget_seconds": args.timeout}
    if args.stage == "network-server":
        address = ipaddress.ip_address(args.bind)
        if address.is_unspecified or address.is_multicast:
            raise StageFailure("iperf3 must bind one concrete DUT address")
        # A single server instance handles exactly one client. The controller
        # launches a new instance for the reverse-direction test.
        result = run_command(["iperf3", "--server", "--one-off", "--bind", args.bind,
                              "--port", str(args.port), "--json"], args.timeout, log, monitor)
        try:
            data = json.loads(log.read_text())
        except ValueError as exc:
            raise StageFailure("iperf3 server did not produce valid JSON") from exc
        if data.get("error"):
            raise StageFailure(f"iperf3 server error: {data['error']}")
        if not data.get("end"):
            raise StageFailure("iperf3 server did not report a completed transfer")
        result["iperf3"] = data
        return result
    if args.stage in {"storage", "storage-removable"}:
        removable = args.stage == "storage-removable"
        reference = None
        with ExitStack() as resources:
            if removable:
                selected = resources.enter_context(removable_storage_root(args.storage_root, output))
                verified = verify_storage(selected, output, removable=True)
            else:
                verified = verify_ufs_storage(args.storage_root or output, output)
            root = resources.enter_context(pin_removable_mount(verified)) if removable else verified["root"]
            size = args.size_mib * 1024 * 1024
            free = shutil.disk_usage(root).free
            reserve_mib = 1 if removable else 512
            if free < size + reserve_mib * 1024 * 1024:
                raise StageFailure(f"Insufficient free space for bounded fio file and {reserve_mib} MiB reserve")
            deadline = time.monotonic() + args.timeout
            scratch = resources.enter_context(tempfile.TemporaryDirectory(prefix="fone-nightly-fio-", dir=root))
            path = Path(scratch) / "data.bin"
            result_path = output / f"{args.stage}-fio.json"
            command = ["fio", "--name=nightly-verify", "--filename=" + path.name,
                       "--size=" + str(size), "--rw=write", "--bs=1M", "--ioengine=psync",
                       "--direct=" + ("0" if removable else "1"), "--iodepth=1", "--numjobs=1", "--verify=crc32c",
                       "--do_verify=1", "--verify_fatal=1", "--verify_dump=0", "--end_fsync=1",
                       "--output-format=json", "--output=" + str(result_path)]
            command_result = run_command(command, args.timeout, log, monitor, cwd=scratch)
            checked = validate_fio_result(result_path, size)
            if getattr(args, "retain_reference", False):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise StageFailure("Storage stage exceeded its verification budget", "timeout")
                identity = storage_file_identity(verified["mount"], path.lstat().st_ino)
                digest = storage_checksum(path, output, args.stage, remaining, monitor)
                retained = reference_path if reference_path is not None else output / STORAGE_REFERENCE
                # Publish the verified inode atomically, including on a retry.
                path.replace(retained)
                reference = {"path": str(retained), "boot_id": boot_id(), "sha256": digest,
                             "size_mib": args.size_mib, **identity}
        result = {"storage": verified, "command": command_result, "verification": checked}
        if reference:
            result["reference"] = reference
        return result
    if args.stage == "selftests":
        root = args.selftest_dir.resolve(strict=True)
        selected = getattr(args, "test", None)
        tests = (selected,) if selected else SELFTESTS
        if selected:
            previous_path = output / "selftests.json"
            if previous_path.exists():
                previous = json.loads(previous_path.read_text())
                if any(value.get("test") == selected for value in previous.get("tests", [])):
                    raise StageFailure(f"Selftest already attempted in this workspace: {selected}")
        results = []
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = str(root / "rseq") + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        for relative in tests:
            binary = root / relative
            if not binary.is_file() or not os.access(binary, os.X_OK):
                raise StageFailure(f"Prepared selftest is missing or not executable: {relative}", "missing_dependency")
        for relative in tests:
            binary = root / relative
            test_log = output / ("selftest-" + relative.replace("/", "-") + ".log")
            result = run_command([str(binary)], args.timeout, test_log,
                                 monitor, env=env, cwd=binary.parent)
            result["test"] = relative
            tap = [line for line in test_log.read_text().splitlines()
                   if re.match(r"^\s*(?:ok|not ok)\b", line)]
            skipped = [line for line in tap if re.search(r"#\s*SKIP\b", line, re.I)]
            failed = [line for line in tap if re.match(r"^\s*not ok\b", line) and line not in skipped]
            result["tap"] = {"cases": len(tap), "skipped": len(skipped), "failed": len(failed)}
            if failed:
                raise StageFailure(f"Selftest reported failing TAP cases: {relative}")
            if tap and len(skipped) == len(tap):
                raise StageFailure(f"Selftest executed no cases (all skipped): {relative}")
            results.append(result)
        return {"tests": results}
    raise StageFailure("Unknown workload")


def merge_selftest_result(previous, result, selected):
    """Keep individual attempts and declare aggregate success only after all four."""
    tests = list(previous.get("tests", []))
    current = result.get("tests", [])
    if not current:
        current = [{"test": selected, "status": result["status"],
                    "error": result.get("error", "Selftest did not complete"),
                    "started_at": result["started_at"], "finished_at": result["finished_at"]}]
    tests.extend(current)
    names = [value.get("test") for value in tests]
    failed = (previous.get("status") not in (None, "pass", "incomplete")
              or result["status"] != "pass" or len(names) != len(set(names)))
    complete = set(names) == set(SELFTESTS) and len(names) == len(SELFTESTS)
    telemetry = [item.get("telemetry", {}) for item in (previous, result)]
    maxima = [item.get("maximum_temperature_mc") for item in telemetry
              if isinstance(item.get("maximum_temperature_mc"), (int, float))]
    merged = {"stage": "selftests", "status": "fail" if failed else "pass" if complete else "incomplete",
              "started_at": previous.get("started_at", result["started_at"]),
              "finished_at": result["finished_at"],
              "duration_seconds": round(previous.get("duration_seconds", 0) + result["duration_seconds"], 3),
              "required_tests": list(SELFTESTS), "tests": tests,
              "telemetry": {"samples": sum(item.get("samples", 0) for item in telemetry),
                            "maximum_temperature_mc": max(maxima) if maxima else None,
                            "error": next((item.get("error") for item in telemetry if item.get("error")), None)}}
    if failed:
        merged["error"] = previous.get("error") or result.get("error") or "Duplicate selftest attempt"
    return merged


def final_check(args):
    base = load_baseline(args.output)
    expected = args.expected_boot_id or base["boot_id"]
    current = boot_id()
    if current != expected:
        raise StageFailure(f"Unexpected reboot: expected {expected}, found {current}")
    log = args.output / "final-dmesg.log"
    run_command(["dmesg", "--raw", "--time-format=raw"], 15, log)
    new_expected_boot = expected != base["boot_id"]
    # The controller explicitly authorizes the new identity after its planned
    # reboot. Inspect that entire boot's log, including early driver failures.
    delta = read_text(log) if new_expected_boot else new_dmesg_lines(
        read_text(args.output / "baseline-dmesg.log"), read_text(log))
    (args.output / "new-dmesg.log").write_text(delta + ("\n" if delta else ""))
    events = kernel_events(delta)
    write_json(args.output / "kernel-events.json", events)
    network = network_counter_report(base.get("network_counters", {}), network_counters(), not new_expected_boot)
    write_json(args.output / "network-counters-final.json", network)
    if events:
        raise StageFailure(f"Found {len(events)} new kernel fault signatures; see kernel-events.json")
    monitor = Monitor(args.output, "final-check", expected, args.max_temp_mc)
    monitor.sample()
    return {"boot_id": current, "new_kernel_events": events, "new_dmesg_lines": len(delta.splitlines()),
            "temperature_max_mc": monitor.maximum_mc,
            "network_counters": network,
            "dmesg_scope": "whole_expected_boot" if new_expected_boot else "since_baseline"}


def collect(args):
    files = [{"path": str(path.relative_to(args.output)), "size_bytes": path.stat().st_size}
             for path in sorted(args.output.rglob("*")) if path.is_file() and not path.is_symlink()]
    return {"artifacts": files, "boot_id": boot_id()}


def is_positive(value, integer=False):
    kinds = int if integer else (int, float)
    return isinstance(value, kinds) and not isinstance(value, bool) and 0 < value < float("inf")


def plan_command(stage, command, budget):
    """One command of a plan with its defaults, or PlanRefused naming the broken rule."""
    if not isinstance(command, dict):
        raise PlanRefused("Every plan command must be a JSON object")
    unknown = set(command) - COMMAND_KEYS
    if unknown:
        raise PlanRefused(f"Plan command has unknown keys: {sorted(unknown)}")
    command = {"log": stage + ".log", "timeout_seconds": None, "result": None, "env": {}, "unset_env": [],
               "cwd": None, "return_output": False, **command}
    argv = command.get("argv")
    if not (isinstance(argv, list) and argv and argv[0] and all(
            isinstance(part, str) and len(part) <= MAX_ARGUMENT_CHARACTERS and "\x00" not in part
            for part in argv)):
        raise PlanRefused(f"Plan command argv must be a non-empty list of strings of at most "
                          f"{MAX_ARGUMENT_CHARACTERS} characters without NUL")
    # Names stay inside the output directory and start with the stage, so history
    # rotation moves them with the stage file they belong to.
    for key in ("log", "result"):
        name = command[key]
        if key == "result" and name is None:
            continue
        if not (isinstance(name, str) and FILE_NAME.fullmatch(name) and name.startswith(stage)
                and name != stage + ".json"):
            raise PlanRefused(f"Plan command {key} must be a plain file name starting with {stage!r}, "
                              f"other than {stage}.json: {name!r}")
    timeout = command["timeout_seconds"]
    if timeout is None and budget is None:
        raise PlanRefused("Plan command timeout_seconds may be null only within a budget_seconds")
    if timeout is not None and not is_positive(timeout):
        raise PlanRefused("Plan command timeout_seconds must be a positive number")
    env = command["env"]
    if not (isinstance(env, dict) and all(isinstance(key, str) and isinstance(value, str)
                                          for key, value in env.items())):
        raise PlanRefused("Plan command env must map strings to strings")
    if not (isinstance(command["unset_env"], list) and all(isinstance(name, str) for name in command["unset_env"])):
        raise PlanRefused("Plan command unset_env must be a list of strings")
    cwd = command["cwd"]
    if cwd is not None and not (isinstance(cwd, str) and cwd.startswith("/") and "\x00" not in cwd):
        raise PlanRefused("Plan command cwd must be an absolute path or null")
    if not isinstance(command["return_output"], bool):
        raise PlanRefused("Plan command return_output must be true or false")
    return command


def read_plan(stage):
    """The host's command plan from stdin, refused whole when it breaks any rule.

    The plan reaches a process running under sudo, so every key and value is checked
    here rather than trusted; a refusal writes no file and starts no command.
    """
    if not STAGE_NAME.fullmatch(stage) or stage in RESERVED_STAGES:
        raise PlanRefused(f"launch does not run stage {stage!r}")
    try:
        text = sys.stdin.read(MAX_PLAN_BYTES + 1)
        if len(text.encode()) > MAX_PLAN_BYTES:
            raise PlanRefused(f"Command plan exceeds {MAX_PLAN_BYTES} bytes")
        plan = json.loads(text)
    except ValueError as exc:
        raise PlanRefused(f"Command plan is not valid JSON: {exc}") from None
    if not isinstance(plan, dict):
        raise PlanRefused("Command plan must be a JSON object")
    unknown = set(plan) - PLAN_KEYS
    if unknown:
        raise PlanRefused(f"Command plan has unknown keys: {sorted(unknown)}")
    plan = {"monitored": True, "budget_seconds": None, "max_temp_mc": None, "host_verdict": None, **plan}
    if not isinstance(plan["monitored"], bool):
        raise PlanRefused("Command plan monitored must be true or false")
    budget = plan["budget_seconds"]
    if budget is not None and not is_positive(budget):
        raise PlanRefused("Command plan budget_seconds must be a positive number or null")
    if plan["max_temp_mc"] is not None and not is_positive(plan["max_temp_mc"], integer=True):
        raise PlanRefused("Command plan max_temp_mc must be a positive integer or null")
    verdict = plan["host_verdict"]
    if verdict is not None and not (isinstance(verdict, str) and HOST_VERDICT.fullmatch(verdict)):
        raise PlanRefused("Command plan host_verdict must match [a-z0-9-]{1,32} or be null")
    commands = plan.get("commands")
    if not isinstance(commands, list) or not 1 <= len(commands) <= MAX_COMMANDS:
        raise PlanRefused(f"Command plan must carry 1-{MAX_COMMANDS} commands")
    plan["commands"] = [plan_command(stage, command, budget) for command in commands]
    bound = budget if budget is not None else sum(command["timeout_seconds"] for command in plan["commands"])
    if bound > HARD_CEILING_SECONDS:
        raise PlanRefused(f"Command plan bound {bound:g} s exceeds the {HARD_CEILING_SECONDS} s ceiling")
    return plan


def launch(args, plan, monitor, output):
    """Run the plan's commands in order under their bounds; no tool is known here.

    Returns (last command result, steps, returned output, truncated). A failure leaves
    the same tuple on the exception as ``launched``, so the reply still shows every
    command that was attempted.
    """
    budget = plan["budget_seconds"]
    started = time.monotonic()
    result, steps, returned, truncated, used = {}, [], {}, False, 0
    try:
        for command in plan["commands"]:
            argv = command["argv"]
            timeout = command["timeout_seconds"]
            if budget is not None:
                remaining = budget - (time.monotonic() - started)
                if remaining <= 0:
                    raise StageFailure(f"Stage {args.stage} exhausted its {budget:g} s budget before {argv[0]}",
                                       "timeout")
                timeout = remaining if timeout is None else min(timeout, remaining)
            log = Path(output) / command["log"]
            env = {**os.environ, **command["env"]} if command["env"] else None
            step = {"title": shlex.join(argv), "status": "failed"}
            steps.append(step)
            try:
                result = run_command(argv, timeout, log, monitor, env=env, cwd=command["cwd"],
                                     unset_env=command["unset_env"])
            except Exception as exc:
                step["error"] = str(exc)
                raise
            finally:
                if command["return_output"] and log.is_file():
                    with log.open("rb") as handle:
                        data = handle.read(OUTPUT_LIMIT_BYTES - used + 1)
                    if used + len(data) > OUTPUT_LIMIT_BYTES:
                        data, truncated = data[:OUTPUT_LIMIT_BYTES - used], True
                    used += len(data)
                    returned[command["log"]] = data.decode(errors="replace")
            step["status"] = "passed"
            if command["result"]:
                write_json(Path(output) / command["result"], result)
        if budget is not None and time.monotonic() - started > budget:
            raise StageFailure(f"Stage {args.stage} exceeded its {budget:g} s budget", "timeout")
    except Exception as exc:
        exc.launched = (result, steps, returned, truncated)
        raise
    return result, steps, returned, truncated


def positive_int(value):
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--max-temp-mc", type=positive_int, default=None,
                        help="optional explicit thermal failure threshold in millidegrees C")
    commands = parser.add_subparsers(dest="stage", required=True)
    command = commands.add_parser("baseline")
    command.add_argument("--replace", action="store_true")
    command = commands.add_parser("memory")
    command.add_argument("--memory", default="16M")
    command.add_argument("--iterations", type=positive_int, default=1)
    command.add_argument("--timeout", type=positive_int, default=60)
    command = commands.add_parser("storage")
    command.add_argument("--storage-root", type=Path)
    command.add_argument("--retain-reference", action="store_true")
    command.add_argument("--size-mib", type=positive_int, default=128)
    command.add_argument("--timeout", type=positive_int, default=60)
    command = commands.add_parser("storage-removable")
    command.add_argument("--storage-root", type=Path)
    command.set_defaults(size_mib=1, timeout=60)
    command = commands.add_parser("storage-after-reboot")
    command.add_argument("--expected-boot-id", required=True)
    command.add_argument("--expected-sha256", required=True)
    command.add_argument("--expected-uuid", required=True)
    command.add_argument("--expected-fsroot", required=True)
    command.add_argument("--expected-inode", type=positive_int, required=True)
    command.add_argument("--size-mib", type=positive_int, default=128)
    command.add_argument("--timeout", type=positive_int, default=60)
    command = commands.add_parser("network-server")
    command.add_argument("--bind", required=True)
    command.add_argument("--port", type=positive_int, default=5201)
    command.add_argument("--timeout", type=positive_int, default=90)
    command = commands.add_parser("selftests")
    command.add_argument("--selftest-dir", required=True, type=Path)
    command.add_argument("--test", choices=SELFTESTS,
                         help="run one native pytest case and retain the aggregate evidence")
    command.add_argument("--timeout", type=positive_int, default=120,
                         help="timeout in seconds per individual binary")
    command = commands.add_parser("final-check")
    command.add_argument("--expected-boot-id")
    commands.add_parser("collect")
    command = commands.add_parser("launch", help="run the command plan read from stdin as this stage")
    command.add_argument("launch_stage", metavar="stage")
    args = parser.parse_args(argv)
    if args.stage == "memory" and (args.memory != "16M" or args.iterations != 1):
        parser.error("Memory integrity workload is bounded to 16M and one complete iteration")
    if args.stage in {"storage", "storage-after-reboot", "memory"} and args.timeout > 60:
        parser.error("Storage/memory stage timeout cannot exceed 60 seconds")
    if args.stage in {"storage", "storage-after-reboot"} and args.size_mib > 128:
        parser.error("Storage test cannot exceed 128 MiB")
    if args.stage == "storage" and args.retain_reference and args.storage_root is not None:
        parser.error("Retained storage reference requires the workload output filesystem")
    if args.stage == "storage-after-reboot" and not re.fullmatch(r"[0-9a-f]{64}", args.expected_sha256):
        parser.error("Expected SHA-256 must contain 64 lowercase hexadecimal digits")
    if args.stage == "network-server" and (args.port > 65535 or args.timeout > 180):
        parser.error("Network server needs a valid port and timeout <=180 seconds")
    if args.stage == "selftests" and args.timeout > 300:
        parser.error("Selftest timeout cannot exceed 300 seconds per binary")
    return args


def print_reply(value):
    """Print the reply line; a reader gone meanwhile must not change the stage's exit code."""
    try:
        print(json.dumps(value, sort_keys=True), flush=True)
    except BrokenPipeError:
        # Interpreter shutdown flushes stdout once more: give it a descriptor that cannot fail.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, LEASE_FD)
        os.close(devnull)


def main(argv=None):
    """Run one stage with the stop handlers installed and the stdout lease armed."""
    global lease_armed
    args = parse_args(argv)
    # In-process callers (tests, the golden run) call main() repeatedly.
    STOP.clear()
    STOP_SIGNALS.clear()
    previous = {sig: signal.signal(sig, stop_requested) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    lease_armed = True
    # Reported in the reply: an "off" lease leaves the load bounded only by its wall clock.
    kind = stdout_kind()
    lease = {"state": "armed" if kind in ("fifo", "socket") else "off", "stdout": kind}
    try:
        return run_stage(args, lease)
    finally:
        lease_armed = False
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_stage(args, lease):
    """Run the stage and print its reply; ``lease`` joins the reply, never a stage document."""
    args.output = args.output.resolve()
    plan = launched = None
    if args.stage == "launch":
        # The plan's stage names the stage file, its history rotation and its telemetry rows.
        args.stage = args.launch_stage
        try:
            plan = read_plan(args.stage)
        except PlanRefused as exc:
            print_reply({"stage": args.stage, "status": exc.status, "error": str(exc), "lease": lease})
            return 2
    # A plain run has no baseline gate and no monitor, and writes nothing under the output.
    plain = plan is not None and not plan["monitored"]
    if not plain:
        args.output.mkdir(parents=True, exist_ok=True)
    if not plain and args.stage != "baseline" and (args.output / (args.stage + ".json")).exists():
        history = args.output / "history" / (args.stage + "-" + str(time.time_ns()))
        history.mkdir(parents=True)
        for path in args.output.iterdir():
            if path.is_file() and (path.name.startswith(args.stage) or
                                  (args.stage == "final-check" and path.name in {
                                      "final-dmesg.log", "new-dmesg.log", "kernel-events.json",
                                      "network-counters-final.json"})):
                shutil.copy2(path, history / path.name)
    result = {"stage": args.stage, "status": "error", "started_at": timestamp()}
    if plan is not None:
        result.update({key: plan[key] for key in ("budget_seconds", "host_verdict") if plan[key] is not None})
    started = time.monotonic()
    monitor = None
    try:
        if args.stage == "baseline":
            result.update(baseline(args))
        elif args.stage == "final-check":
            result.update(final_check(args))
        elif args.stage == "storage-after-reboot":
            result.update(storage_after_reboot(args))
        elif args.stage == "collect":
            result.update(collect(args))
        elif plain:
            with tempfile.TemporaryDirectory(prefix="fone-plain-") as logs:
                launched = launch(args, plan, None, logs)
            result.update(launched[0])
        elif plan is not None:
            base = load_baseline(args.output)
            monitor = Monitor(args.output, args.stage, base["boot_id"], plan["max_temp_mc"])
            with monitor:
                launched = launch(args, plan, monitor, args.output)
                result.update(launched[0])
            if monitor.error:
                raise StageFailure(monitor.error)
        else:
            base = load_baseline(args.output)
            monitor = Monitor(args.output, args.stage, base["boot_id"], args.max_temp_mc)
            with ExitStack() as resources:
                reference_path = None
                if getattr(args, "retain_reference", False):
                    pending = resources.enter_context(tempfile.TemporaryDirectory(
                        prefix=".storage-reference-", dir=args.output))
                    reference_path = Path(pending) / "data.bin"
                with monitor:
                    result.update(workload(args, monitor, reference_path=reference_path))
                if monitor.error:
                    raise StageFailure(monitor.error)
                if reference_path is not None:
                    retained = args.output / STORAGE_REFERENCE
                    reference_path.replace(retained)
                    result["reference"]["path"] = str(retained)
        # A stop request that arrived outside a command (while sampling, between steps)
        # still makes the stage interrupted, never a pass.
        check_stop(lease=False)
        result["status"] = "pass"
    except StageFailure as exc:
        launched = getattr(exc, "launched", launched)
        result.update(status=exc.status, error=str(exc))
    except (OSError, ValueError, KeyError) as exc:
        launched = getattr(exc, "launched", launched)
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    finally:
        if result["status"] != "pass":
            result.pop("reference", None)
        result.update(finished_at=timestamp(), duration_seconds=round(time.monotonic() - started, 3))
        if monitor is not None:
            result["telemetry"] = {"samples": monitor.samples, "maximum_temperature_mc": monitor.maximum_mc,
                                   "error": monitor.error}
        result_path = args.output / (args.stage + ".json")
        # A failed attempt to capture a new baseline must not destroy the last
        # successful baseline or make its kernel log comparison unavailable.
        if args.stage == "baseline" and result["status"] != "pass" and result_path.exists():
            result_path = args.output / "baseline-attempt.json"
        if args.stage == "selftests" and args.test:
            previous = json.loads(result_path.read_text()) if result_path.exists() else {}
            merged = merge_selftest_result(previous, result, args.test)
            attempt = args.output / "selftest-attempts" / (args.test.replace("/", "-") + ".json")
            attempt.parent.mkdir(exist_ok=True)
            if attempt.exists():
                attempt = attempt.with_name(attempt.stem + "-" + str(time.time_ns()) + ".json")
            write_json(attempt, result)
            write_json(result_path, merged)
        elif not plain:
            write_json(result_path, result)
        reply = result
        if plan is not None:
            # The reply adds what the host shows and parses; the stage file stays the document.
            _, steps, returned, truncated = launched or ({}, [], {}, False)
            reply = {**result, "steps": steps}
            if returned:
                reply["output"] = returned
            if truncated:
                reply["truncated"] = True
        print_reply({**reply, "lease": lease})
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the runner.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
