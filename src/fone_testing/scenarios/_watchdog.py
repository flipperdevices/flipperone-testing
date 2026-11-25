"""Services every stage scenario shares; a sibling module, never started itself.

A stage scenario imports this module and reaches every name as ``_watchdog.<name>``:
the stop flag, the lease and the patched constants (PROC, SYS, SAMPLE_SECONDS) exist
once, here, so a stage and its tests see the same values. The scenario is the direct
child of sudo and owns its commands' groups.
"""
import contextlib
import csv
import datetime as dt
import fcntl
import io
import json
import os
from pathlib import Path
import re
import select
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
# Telemetry period of a monitored stage; a module constant so tests can shorten it.
SAMPLE_SECONDS = 5
# Set by the signal handlers, turned into an interrupted stage by run_command's loop. A
# handler that raised could abort a group kill when a second signal arrived meanwhile.
STOP = threading.Event()
STOP_SIGNALS = []
# The SSH channel: the controller is gone when the reader of this descriptor is.
LEASE_FD = 1
lease_armed = False
# The host writes its request at once and closes stdin; a stream still open after this is refused.
REQUEST_SECONDS = 10
# The files each stage owns at the top of results/, by exact name; "<i>" stands for a decimal
# index. History rotation takes exactly these, and a launch plan may write no others. Never
# owned: baseline* (baseline keeps its own replace history), telemetry.csv (every stage
# appends), selftest-<name>.log and selftest-attempts/ (kept across attempts), history/ and the
# retained storage reference.
STAGE_FILES = {
    "final-check": ("final-check.json", "final-dmesg.log", "new-dmesg.log", "kernel-events.json",
                    "network-counters-final.json"),
    "storage": ("storage.json", "storage.log", "storage-fio.json", "storage-findmnt.log", "storage-lsblk-<i>.log",
                "storage-sha256.log"),
    "storage-removable": ("storage-removable.json", "storage-removable.log", "storage-removable-fio.json",
                          "storage-removable-findmnt.log", "storage-removable-lsblk-<i>.log",
                          "storage-removable-mount.log", "storage-removable-unmount.log"),
    "storage-after-reboot": ("storage-after-reboot.json", "storage-after-reboot-findmnt.log",
                             "storage-after-reboot-sha256.log", "storage-after-reboot-checksum.json"),
    "selftests": ("selftests.json",),
    "cpu": ("cpu.json", "cpu.log"),
    "memory": ("memory.json", "memory.log", "memory-stress.log", "memory-stress.json"),
    "network-server": ("network-server.json", "network-server.log"),
}


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace").strip()


def boot_id():
    return read_text(PROC / "sys/kernel/random/boot_id")


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


class StageFailure(Exception):
    def __init__(self, message, status="error"):
        super().__init__(message)
        self.status = status


class Refused(StageFailure):
    """A request the stage will not run: nothing is written and nothing started."""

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
                # Gone: once reaped, its pid may name another group, which must not get the SIGKILL.
                break
            time.sleep(0.05)
        else:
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


def run_command(argv, timeout, logfile, monitor=None, env=None, cwd=None, *, unset_env=(), ready=None,
                interruptible=True):
    """No shell; every command owns a process group and has a wall clock bound.

    ``ready()`` is called before the first wait and on every tick until it returns
    True, only while the command runs: a port that listens after the command ended
    is not that command's server. A cleanup command that must run after a stop
    (``interruptible=False``) ignores the stop flag and the lease, never its bound.
    """
    if not shutil.which(argv[0]):
        raise StageFailure(f"Required executable is missing: {argv[0]}", "missing_dependency")
    if unset_env:
        env = dict(env or os.environ)
        for name in unset_env:
            env.pop(name, None)
    if interruptible:
        check_stop()
    started = time.monotonic()
    process = None
    result = {"argv": list(argv), "started_at": timestamp(), "timeout_seconds": timeout}
    try:
        with Path(logfile).open("w") as log:
            process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True, env=env, cwd=cwd)
            while process.poll() is None:
                if interruptible:
                    check_stop()
                if monitor is not None and monitor.error:
                    raise StageFailure(monitor.error)
                if time.monotonic() - started >= timeout:
                    raise StageFailure(f"Command exceeded {timeout} seconds: {argv[0]}", "timeout")
                if ready is not None and ready():
                    ready = None
                time.sleep(0.1)
            result["returncode"] = process.returncode
    finally:
        if process is not None:
            terminate_group(process)
        result["duration_seconds"] = round(time.monotonic() - started, 3)
    if result["returncode"] != 0:
        raise StageFailure(f"Command exited {result['returncode']}: {argv[0]}; see {Path(logfile).name}")
    return result


def load_baseline(output):
    try:
        value = json.loads((Path(output) / "baseline.json").read_text())
        if value.get("status") != "pass" or not value.get("boot_id"):
            raise ValueError("Baseline did not pass")
        return value
    except (OSError, ValueError) as exc:
        raise StageFailure("A successful baseline stage is required") from exc


def owned(stage, name):
    """True when ``name`` is one of ``stage``'s files in STAGE_FILES."""
    return any(re.fullmatch("[0-9]+".join(map(re.escape, entry.split("<i>"))), name)
               for entry in STAGE_FILES.get(stage, ()))


def rotate(output, stage):
    """Move the stage's own files of its last attempt into history/<stage>-<ns>/.

    Moved, not copied: a new attempt that fails early leaves none of the last one's files
    beside its own stage file.
    """
    history = output / "history"
    history.mkdir(exist_ok=True)
    history = history / (stage + "-" + str(time.time_ns()))
    history.mkdir()
    for path in sorted(output.iterdir()):
        if path.is_file() and owned(stage, path.name):
            os.replace(path, history / path.name)


# The stage statuses that are their envelope's error_code; "error" and "fail" carry none.
ERROR_CODES = ("refused", "interrupted", "timeout", "missing_dependency", "missing_removable")


def print_reply(reply, lease):
    """Print the stage's reply envelope; a reader gone meanwhile must not change the stage's exit code.

    ``reply`` is what the host reads of the stage (its document; a launch adds ``steps``,
    ``output`` and ``truncated``): its ``steps`` become the envelope's, the rest its value,
    and ``lease`` its diagnostics. Only a ``pass`` passes. A failed load monitor is the
    code and the error whatever status it led to, as the host gates on it first.
    """
    value = {key: item for key, item in reply.items() if key != "steps"}
    envelope = {"status": "passed", "value": value, "error": None, "diagnostics": {"lease": lease},
                "steps": reply.get("steps", [])}
    status = value.get("status")
    if status != "pass":
        monitoring = value.get("telemetry", {}).get("error")
        envelope.update(status="failed",
                        error=monitoring or value.get("error") or f"Stage ended with status {status}")
        code = "load_monitoring_failed" if monitoring else status
        if code == "load_monitoring_failed" or code in ERROR_CODES:
            envelope["error_code"] = code
    try:
        print(json.dumps(envelope, sort_keys=True), flush=True)
    except BrokenPipeError:
        # Interpreter shutdown flushes stdout once more: give it a descriptor that cannot fail.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, LEASE_FD)
        os.close(devnull)


def read_stream(fd, limit):
    """Bytes from ``fd`` up to EOF in 0.1 s slices, so a stop is not deferred while the stream stays open.

    Refused past ``limit`` bytes or REQUEST_SECONDS without EOF; a stop raises ``interrupted``.
    """
    chunks, size = [], 0
    deadline = time.monotonic() + REQUEST_SECONDS
    while True:
        check_stop(lease=False)
        if time.monotonic() >= deadline:
            raise Refused(f"Request did not end within {REQUEST_SECONDS} seconds")
        if not select.select([fd], [], [], 0.1)[0]:
            continue
        chunk = os.read(fd, limit + 1 - size)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        size += len(chunk)
        if size > limit:
            raise Refused(f"Request exceeds {limit} bytes")


def read_request(limit):
    """The host's JSON object from stdin, at most ``limit`` bytes; Refused for anything else, never a traceback."""
    try:
        try:
            fd = sys.stdin.fileno()
        except (io.UnsupportedOperation, AttributeError, ValueError):
            # In-process callers (tests, the golden run) give a StringIO.
            text = sys.stdin.read(limit + 1)
        else:
            text = read_stream(fd, limit).decode()
        if len(text.encode()) > limit:
            raise Refused(f"Request exceeds {limit} bytes")
        request = json.loads(text)
    except (ValueError, RecursionError) as exc:
        # ValueError also covers bytes that are not UTF-8 and over-long integers;
        # deep nesting raises RecursionError.
        raise Refused(f"Request is not valid JSON: {type(exc).__name__}: {exc}") from None
    if not isinstance(request, dict):
        raise Refused("Request must be a JSON object")
    return request


def output_path(request):
    """The request's ``output`` directory: an absolute, normalised path without NUL, else Refused."""
    output = request.get("output")
    if not (isinstance(output, str) and "\x00" not in output and output.startswith("/")
            and os.path.normpath(output) == output):
        raise Refused("Request output must be an absolute normalised path")
    if os.path.basename(output) != "results":
        # The host always sends <remote>/results: a stage never writes into /, /etc or the workspace itself.
        raise Refused("Request output must be a directory named results")
    return Path(output)


def prepare_output(path):
    """Create or accept ``path`` (results/) as the directory a root stage writes into, else StageFailure.

    Defence in depth, not a privilege boundary: the workspace and results/ must be real
    directories (lstat, never a link), not writable by others and owned by root or the
    invoking user. A group-writable workspace is accepted: the lab user creates it under
    the lab umask. results/ is created without parents.
    """
    owners = {0, os.getuid()}
    if os.environ.get("SUDO_UID", "").isdigit():
        owners.add(int(os.environ["SUDO_UID"]))

    def check(directory, what):
        try:
            info = os.lstat(directory)
        except FileNotFoundError:
            raise StageFailure(f"Output {what} does not exist: {directory}") from None
        if not stat.S_ISDIR(info.st_mode):
            raise StageFailure(f"Output {what} is not a directory (a symbolic link is refused): {directory}")
        if info.st_mode & stat.S_IWOTH:
            raise StageFailure(f"Output {what} is writable by others: {directory}")
        if info.st_uid not in owners:
            raise StageFailure(f"Output {what} belongs to uid {info.st_uid}, not root or the invoking user: "
                               f"{directory}")

    check(path.parent, "workspace")
    try:
        os.mkdir(path, 0o755)
    except FileExistsError:
        pass
    check(path, "directory")


def serve(argv, prepare):
    """``prepare(argv, lease)`` with the stop handlers installed and the stdout lease armed; its exit code."""
    global lease_armed
    # In-process callers (tests, the golden run) start stages repeatedly.
    STOP.clear()
    STOP_SIGNALS.clear()
    previous = {sig: signal.signal(sig, stop_requested) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    lease_armed = True
    # Reported in the reply: an "off" lease leaves the load bounded only by its wall clock.
    kind = stdout_kind()
    lease = {"state": "armed" if kind in ("fifo", "socket") else "off", "stdout": kind}
    try:
        return prepare(argv, lease)
    finally:
        lease_armed = False
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_stage(stage, output, body, *, lease, monitored, rotate, writes=True, max_temp_mc=None, extra=None,
              reply=None, write=None, prepare=None, publish=None, previous=None):
    """Run ``body(monitor, directory)`` as stage ``stage``, write its stage file and print its reply; 0 or 1.

    ``monitored`` adds the baseline gate and the telemetry Monitor, ``rotate`` moves the
    last attempt's own files into history/ when <stage>.json exists, and without ``writes``
    nothing is written under ``output``: the body's logs go to a temporary directory.
    With ``writes`` the stage first verifies ``output`` (prepare_output); a refused
    directory gets an error reply and no stage file. ``previous()`` runs right before the
    rotation, so a stage reads there what the rotation moves away. ``write(result)``
    replaces the default stage file, ``reply(result)`` the reply value; ``lease`` goes to the
    reply envelope's diagnostics, never a stage document. A monitored stage may also give
    ``prepare()``, a context manager held around the monitor, and ``publish(result)``,
    called inside it once the monitor's last sample passed.
    """
    output = Path(output)
    started_at = timestamp()
    result = {"stage": stage, "status": "error", "started_at": started_at, **(extra or {})}
    started = time.monotonic()
    monitor = None
    verified = False
    try:
        if writes:
            prepare_output(output)
            verified = True
            if previous is not None:
                previous()
            if rotate and (output / (stage + ".json")).exists():
                # The flag shadows the module's function of the same name.
                globals()["rotate"](output, stage)
            # The stage clock starts after the rotation, so its duration is the body's.
            started = time.monotonic()
        if not writes:
            with tempfile.TemporaryDirectory(prefix="fone-plain-") as logs:
                result.update(body(None, logs))
        elif monitored:
            base = load_baseline(output)
            monitor = Monitor(output, stage, base["boot_id"], max_temp_mc)
            with prepare() if prepare is not None else contextlib.nullcontext():
                with monitor:
                    result.update(body(monitor, output))
                if monitor.error:
                    raise StageFailure(monitor.error)
                if publish is not None:
                    # A stop after the last sample must not leave a new reference behind an interrupted stage.
                    check_stop(lease=False)
                    publish(result)
        else:
            result.update(body(None, output))
        # A stop request that arrived outside a command (while sampling, between steps)
        # still makes the stage interrupted, never a pass.
        check_stop(lease=False)
        result["status"] = "pass"
    except StageFailure as exc:
        result.update(status=exc.status, error=str(exc))
    except (OSError, ValueError, KeyError) as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    finally:
        # The body's command result carries its own started_at; the stage file keeps the stage's.
        result.update(started_at=started_at, finished_at=timestamp(),
                      duration_seconds=round(time.monotonic() - started, 3))
        if monitor is not None:
            result["telemetry"] = {"samples": monitor.samples, "maximum_temperature_mc": monitor.maximum_mc,
                                   "error": monitor.error}
        if verified:
            if write is None:
                write_json(output / (stage + ".json"), result)
            else:
                write(result)
        print_reply(result if reply is None else reply(result), lease)
    # The exit code of the envelope's status: passed exactly when the stage passed.
    return 0 if result["status"] == "pass" else 1
