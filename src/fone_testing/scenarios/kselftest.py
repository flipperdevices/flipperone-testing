#!/usr/bin/env python3
"""The kernel selftest stage ``selftests``: the prepared kselftest binaries of the tool bundle.

``kselftest.py run`` reads its request from stdin, refuses it whole when it breaks a rule
(nothing written), and otherwise runs the stage on the shared stage services of
``_watchdog``. One request runs one binary (``test``) or all of them; per binary attempts
add up in the aggregate ``selftests.json``, which passes only once every binary passed.
Each binary runs in its own process group, killed with its descendants on a stop.
"""
import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace

import _watchdog


# The device copy of the host's list (domains/compute/selftests.py): this file runs alone on the DUT.
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
MAX_REQUEST_BYTES = 4096
REQUEST_KEYS = {"output", "selftest_dir", "test", "timeout", "max_temp_mc"}
DEFAULT_TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 300


def workload(args, monitor):
    output = args.output
    root = args.selftest_dir.resolve(strict=True)
    selected = getattr(args, "test", None)
    tests = (selected,) if selected else SELFTESTS
    if selected and any(value.get("test") == selected for value in args.previous.get("tests", [])):
        raise _watchdog.StageFailure(f"Selftest already attempted in this workspace: {selected}")
    results = []
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = str(root / "rseq") + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    for relative in tests:
        binary = root / relative
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise _watchdog.StageFailure(f"Prepared selftest is missing or not executable: {relative}",
                                         "missing_dependency")
    for relative in tests:
        binary = root / relative
        test_log = output / ("selftest-" + relative.replace("/", "-") + ".log")
        result = _watchdog.run_command([str(binary)], args.timeout, test_log,
                                       monitor, env=env, cwd=binary.parent)
        result["test"] = relative
        tap = [line for line in test_log.read_text().splitlines()
               if re.match(r"^\s*(?:ok|not ok)\b", line)]
        skipped = [line for line in tap if re.search(r"#\s*SKIP\b", line, re.I)]
        failed = [line for line in tap if re.match(r"^\s*not ok\b", line) and line not in skipped]
        result["tap"] = {"cases": len(tap), "skipped": len(skipped), "failed": len(failed)}
        if failed:
            raise _watchdog.StageFailure(f"Selftest reported failing TAP cases: {relative}")
        if tap and len(skipped) == len(tap):
            raise _watchdog.StageFailure(f"Selftest executed no cases (all skipped): {relative}")
        results.append(result)
    return {"tests": results}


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


def read_previous(args):
    """The aggregate of the earlier attempts, read before the rotation moves it into history/.

    One that cannot be read stays where it is (``args.previous`` None): the attempt fails
    before the rotation, and no merge writes over the only record of the earlier attempts.
    """
    path = args.output / "selftests.json"
    if not path.exists():
        args.previous = {}
        return
    args.previous = None
    try:
        previous = json.loads(path.read_text())
    except ValueError as exc:
        # Also bytes that are not UTF-8.
        raise _watchdog.StageFailure(f"The earlier selftests.json is not valid JSON and is kept: {exc}") from None
    if not isinstance(previous, dict):
        raise _watchdog.StageFailure("The earlier selftests.json is not a JSON object and is kept")
    args.previous = previous


def write_attempt(args, result):
    """The stage file of a ``test`` request: its attempt file, then the earlier aggregate with it merged in."""
    result_path = args.output / "selftests.json"
    merged = None if args.previous is None else merge_selftest_result(args.previous, result, args.test)
    attempt = args.output / "selftest-attempts" / (args.test.replace("/", "-") + ".json")
    attempt.parent.mkdir(exist_ok=True)
    if attempt.exists():
        attempt = attempt.with_name(attempt.stem + "-" + str(time.time_ns()) + ".json")
    _watchdog.write_json(attempt, result)
    if merged is not None:
        _watchdog.write_json(result_path, merged)


def positive(value):
    """A whole number above zero; a JSON true is no number here."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def parse_request(request):
    """The stage's options from the host's request, refused whole when it breaks any rule.

    The request reaches a process running under sudo, so every key and value is checked
    here; the namespace carries the attribute names the stage code reads.
    """
    unknown = set(request) - REQUEST_KEYS
    if unknown:
        raise _watchdog.Refused(f"selftests request has unknown keys: {sorted(unknown)}")
    args = SimpleNamespace(**{"test": None, "timeout": DEFAULT_TIMEOUT_SECONDS, "max_temp_mc": None, **request})
    args.stage = "selftests"
    # Not resolved: prepare_output must see a symbolic link in place of results/ or its workspace.
    args.output = _watchdog.output_path(request)
    directory = request.get("selftest_dir")
    if not (isinstance(directory, str) and "\x00" not in directory and directory.startswith("/")
            and os.path.normpath(directory) == directory):
        raise _watchdog.Refused("Request selftest_dir must be an absolute normalised path")
    args.selftest_dir = Path(directory)
    if "test" in request and request["test"] not in SELFTESTS:
        raise _watchdog.Refused(f"Request test must be one of {list(SELFTESTS)}")
    if not (positive(args.timeout) and args.timeout <= MAX_TIMEOUT_SECONDS):
        raise _watchdog.Refused(f"Selftest timeout must be a positive integer of at most "
                                f"{MAX_TIMEOUT_SECONDS} seconds per binary")
    if args.max_temp_mc is not None and not positive(args.max_temp_mc):
        raise _watchdog.Refused("Request max_temp_mc must be a positive integer or null")
    return args


def run(argv, lease):
    """Stage ``selftests`` for ``argv == ['run']`` under the armed lease; its exit code."""
    if argv != ["run"]:
        _watchdog.print_reply({"status": "refused", "error": "usage: kselftest.py run", "lease": lease})
        return 2
    try:
        args = parse_request(_watchdog.read_request(MAX_REQUEST_BYTES))
    except _watchdog.StageFailure as exc:
        # Refused, or interrupted while the request was read: nothing written.
        _watchdog.print_reply({"stage": "selftests", "status": exc.status, "error": str(exc), "lease": lease})
        return 2 if isinstance(exc, _watchdog.Refused) else 1
    # One binary's attempt joins the aggregate; a run of all four writes selftests.json itself.
    args.previous = {}
    return _watchdog.run_stage(args.stage, args.output, lambda monitor, _directory: workload(args, monitor),
                               lease=lease, monitored=True, rotate=True, writes=True, max_temp_mc=args.max_temp_mc,
                               previous=(lambda: read_previous(args)) if args.test else None,
                               write=(lambda result: write_attempt(args, result)) if args.test else None)


def main(argv=None):
    """Run ``run`` with the stop handlers installed and the stdout lease armed."""
    return _watchdog.serve(sys.argv[1:] if argv is None else list(argv), run)


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the stage.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
