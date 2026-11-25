#!/usr/bin/env python3
"""Bounded, standalone Linux checks for an already prepared Flipper One DUT.

The controller copies this file to the DUT and collects the output directory.
No installation, firmware changes, reboot, or device configuration is performed.
"""

import argparse
import csv
import datetime as dt
import fcntl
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
# Telemetry period of a monitored stage; a module constant so tests can shorten it.
SAMPLE_SECONDS = 5
# Set by the signal handlers, turned into an interrupted stage by run_command's loop. A
# handler that raised could abort a group kill when a second signal arrived meanwhile.
STOP = threading.Event()
STOP_SIGNALS = []
# The SSH channel: the controller is gone when the reader of this descriptor is.
LEASE_FD = 1
lease_armed = False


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


def run_command(argv, timeout, logfile, monitor=None, env=None, cwd=None, *, unset_env=(), ready=None):
    """No shell; every command owns a process group and has a wall clock bound.

    ``ready()`` is called before the first wait and on every tick until it returns
    True, only while the command runs: a port that listens after the command ended
    is not that command's server.
    """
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


def workload(args, monitor):
    output = args.output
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


def collect(args):
    files = [{"path": str(path.relative_to(args.output)), "size_bytes": path.stat().st_size}
             for path in sorted(args.output.rglob("*")) if path.is_file() and not path.is_symlink()]
    return {"artifacts": files, "boot_id": boot_id()}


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
    command = commands.add_parser("selftests")
    command.add_argument("--selftest-dir", required=True, type=Path)
    command.add_argument("--test", choices=SELFTESTS,
                         help="run one native pytest case and retain the aggregate evidence")
    command.add_argument("--timeout", type=positive_int, default=120,
                         help="timeout in seconds per individual binary")
    commands.add_parser("collect")
    args = parser.parse_args(argv)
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
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / (args.stage + ".json")).exists():
        history = args.output / "history" / (args.stage + "-" + str(time.time_ns()))
        history.mkdir(parents=True)
        for path in args.output.iterdir():
            if path.is_file() and path.name.startswith(args.stage):
                shutil.copy2(path, history / path.name)
    result = {"stage": args.stage, "status": "error", "started_at": timestamp()}
    started = time.monotonic()
    monitor = None
    try:
        if args.stage == "collect":
            result.update(collect(args))
        else:
            base = load_baseline(args.output)
            monitor = Monitor(args.output, args.stage, base["boot_id"], args.max_temp_mc)
            with monitor:
                result.update(workload(args, monitor))
            if monitor.error:
                raise StageFailure(monitor.error)
        # A stop request that arrived outside a command (while sampling, between steps)
        # still makes the stage interrupted, never a pass.
        check_stop(lease=False)
        result["status"] = "pass"
    except StageFailure as exc:
        result.update(status=exc.status, error=str(exc))
    except (OSError, ValueError, KeyError) as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    finally:
        result.update(finished_at=timestamp(), duration_seconds=round(time.monotonic() - started, 3))
        if monitor is not None:
            result["telemetry"] = {"samples": monitor.samples, "maximum_temperature_mc": monitor.maximum_mc,
                                   "error": monitor.error}
        result_path = args.output / (args.stage + ".json")
        if args.stage == "selftests" and args.test:
            previous = json.loads(result_path.read_text()) if result_path.exists() else {}
            merged = merge_selftest_result(previous, result, args.test)
            attempt = args.output / "selftest-attempts" / (args.test.replace("/", "-") + ".json")
            attempt.parent.mkdir(exist_ok=True)
            if attempt.exists():
                attempt = attempt.with_name(attempt.stem + "-" + str(time.time_ns()) + ".json")
            write_json(attempt, result)
            write_json(result_path, merged)
        else:
            write_json(result_path, result)
        print_reply({**result, "lease": lease})
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the runner.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
