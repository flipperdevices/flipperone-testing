#!/usr/bin/env python3
"""The launch action: run the host's command plan on stdin as one stage, with no tool knowledge.

``launcher.py launch <stage>`` reads the plan and the output directory from stdin,
refuses it whole when it breaks a rule, and otherwise runs its commands in order under
their bounds on the shared stage services of ``_watchdog``.
"""
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

import _watchdog


# The launcher's own bound on any plan, whatever the host asks: four times the longest
# plan of this phase (cpu, 150 s) and above the 300 s per-binary selftest bound, so a
# mistaken ten-hour plan cannot run.
HARD_CEILING_SECONDS = 600
MAX_PLAN_BYTES = 65536
MAX_COMMANDS = 8
MAX_ARGUMENT_CHARACTERS = 4096
# Across all logs returned in one reply (a 60 s two-stream iperf3 server log is 43.2 kB).
OUTPUT_LIMIT_BYTES = 262144
# The only stages launch runs. A stage name is the prefix of every file its plan writes and
# of its history rotation, so no entry may equal another stage or a file a stage writes
# itself, nor be followed by "-" or "." at the start of one (base/baseline, t/telemetry.csv,
# history). Extension point: a later stage is added here, and
# test_launch_stages_own_their_file_names in tests/framework/unit/test_launcher_plan.py checks it.
LAUNCH_STAGES = ("cpu", "memory", "network-server")
# What follows "<stage>-" in a plan's log or result name: no separator, no dot, so no "..".
FILE_SUFFIX = r"[a-z0-9][a-z0-9_-]{0,31}"
HOST_VERDICT = re.compile(r"[a-z0-9-]{1,32}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLAN_KEYS = {"monitored", "budget_seconds", "max_temp_mc", "host_verdict", "commands", "output"}
COMMAND_KEYS = {"argv", "log", "timeout_seconds", "result", "env", "unset_env", "cwd", "return_output",
                "ready_tcp_port"}
# The state column of /proc/net/tcp{,6} for a listening socket (TCP_LISTEN).
TCP_LISTEN = "0A"


def is_positive(value, integer=False):
    kinds = int if integer else (int, float)
    return isinstance(value, kinds) and not isinstance(value, bool) and 0 < value < float("inf")


def plan_command(stage, command, budget):
    """One command of a plan with its defaults, or Refused naming the broken rule."""
    if not isinstance(command, dict):
        raise _watchdog.Refused("Every plan command must be a JSON object")
    unknown = set(command) - COMMAND_KEYS
    if unknown:
        raise _watchdog.Refused(f"Plan command has unknown keys: {sorted(unknown)}")
    command = {"log": stage + ".log", "timeout_seconds": None, "result": None, "env": {}, "unset_env": [],
               "cwd": None, "return_output": False, "ready_tcp_port": None, **command}
    argv = command.get("argv")
    if not (isinstance(argv, list) and argv and argv[0] and all(
            isinstance(part, str) and len(part) <= MAX_ARGUMENT_CHARACTERS and "\x00" not in part
            for part in argv)):
        raise _watchdog.Refused(f"Plan command argv must be a non-empty list of strings of at most "
                                f"{MAX_ARGUMENT_CHARACTERS} characters without NUL")
    # Names stay inside the output directory and in the stage's own namespace, so history
    # rotation moves them with the stage file they belong to and no other file is touched.
    names = re.compile(re.escape(stage) + r"(?:\.log|-" + FILE_SUFFIX + r"\.(?:log|json))")
    for key in ("log", "result"):
        name = command[key]
        if key == "result" and name is None:
            continue
        if not (isinstance(name, str) and names.fullmatch(name)):
            raise _watchdog.Refused(f"Plan command {key} must be {stage}.log or {stage}-<suffix>.log/.json "
                                    f"with a suffix matching {FILE_SUFFIX}: {name!r}")
    timeout = command["timeout_seconds"]
    if timeout is None and budget is None:
        raise _watchdog.Refused("Plan command timeout_seconds may be null only within a budget_seconds")
    if timeout is not None and not is_positive(timeout):
        raise _watchdog.Refused("Plan command timeout_seconds must be a positive number")
    env = command["env"]
    # Names and values execve can take; anything else would fail only when the command starts.
    if not (isinstance(env, dict) and all(isinstance(key, str) and ENV_NAME.fullmatch(key) and isinstance(value, str)
                                          and "\x00" not in value for key, value in env.items())):
        raise _watchdog.Refused(f"Plan command env must map names matching {ENV_NAME.pattern} to strings without NUL")
    if not (isinstance(command["unset_env"], list) and all(isinstance(name, str) and ENV_NAME.fullmatch(name)
                                                           for name in command["unset_env"])):
        raise _watchdog.Refused(f"Plan command unset_env must be a list of names matching {ENV_NAME.pattern}")
    cwd = command["cwd"]
    if cwd is not None and not (isinstance(cwd, str) and cwd.startswith("/") and "\x00" not in cwd):
        raise _watchdog.Refused("Plan command cwd must be an absolute path or null")
    if not isinstance(command["return_output"], bool):
        raise _watchdog.Refused("Plan command return_output must be true or false")
    port = command["ready_tcp_port"]
    if port is not None and not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        raise _watchdog.Refused("Plan command ready_tcp_port must be a TCP port 1-65535 or null")
    return command


def read_plan(stage):
    """The host's command plan from stdin, refused whole when it breaks any rule.

    The plan reaches a process running under sudo, so every key and value is checked
    here rather than trusted; a refusal writes no file and starts no command. Its
    ``output`` becomes the stage's output directory (a Path).
    """
    if stage not in LAUNCH_STAGES:
        raise _watchdog.Refused(f"launch does not run stage {stage!r}; it runs {', '.join(LAUNCH_STAGES)}")
    plan = _watchdog.read_request(MAX_PLAN_BYTES)
    unknown = set(plan) - PLAN_KEYS
    if unknown:
        raise _watchdog.Refused(f"Command plan has unknown keys: {sorted(unknown)}")
    plan = {"monitored": True, "budget_seconds": None, "max_temp_mc": None, "host_verdict": None, **plan}
    plan["output"] = _watchdog.output_path(plan)
    if not isinstance(plan["monitored"], bool):
        raise _watchdog.Refused("Command plan monitored must be true or false")
    budget = plan["budget_seconds"]
    if budget is not None and not is_positive(budget):
        raise _watchdog.Refused("Command plan budget_seconds must be a positive number or null")
    if plan["max_temp_mc"] is not None and not is_positive(plan["max_temp_mc"], integer=True):
        raise _watchdog.Refused("Command plan max_temp_mc must be a positive integer or null")
    verdict = plan["host_verdict"]
    if verdict is not None and not (isinstance(verdict, str) and HOST_VERDICT.fullmatch(verdict)):
        raise _watchdog.Refused("Command plan host_verdict must match [a-z0-9-]{1,32} or be null")
    commands = plan.get("commands")
    if not isinstance(commands, list) or not 1 <= len(commands) <= MAX_COMMANDS:
        raise _watchdog.Refused(f"Command plan must carry 1-{MAX_COMMANDS} commands")
    plan["commands"] = [plan_command(stage, command, budget) for command in commands]
    written = [command[key] for command in plan["commands"] for key in ("log", "result") if command[key]]
    if len(written) != len(set(written)):
        # A second writer would overwrite the first command's log or result.
        raise _watchdog.Refused(f"Command plan names a log or result file twice: {sorted(written)}")
    bound = budget if budget is not None else sum(command["timeout_seconds"] for command in plan["commands"])
    if bound > HARD_CEILING_SECONDS:
        raise _watchdog.Refused(f"Command plan bound {bound:g} s exceeds the {HARD_CEILING_SECONDS} s ceiling")
    return plan


def listening(port):
    """True when the kernel lists a TCP socket listening on ``port``, on any local address.

    Read from /proc/net/tcp and tcp6, never by connecting: a probe connection would be
    the one client of a one-off server. A missing or unreadable table lists nothing.
    """
    for name in ("tcp", "tcp6"):
        try:
            rows = (_watchdog.PROC / "net" / name).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            # sl, local_address (hex address:port), rem_address, st, ...
            columns = row.split()
            if len(columns) < 4 or columns[3] != TCP_LISTEN:
                continue
            try:
                if int(columns[1].rpartition(":")[2], 16) == port:
                    return True
            except ValueError:
                continue
    return False


def announce_ready(port):
    """Print the ready line once ``port`` listens; True once printed (or nobody can read it)."""
    if not listening(port):
        return False
    try:
        print(json.dumps({"event": "ready", "port": port}), flush=True)
    except BrokenPipeError:
        # The lease check ends the stage; a ready line never fails it.
        pass
    return True


def launch(stage, plan, monitor, output):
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
                    raise _watchdog.StageFailure(f"Stage {stage} exhausted its {budget:g} s budget before {argv[0]}",
                                                 "timeout")
                timeout = remaining if timeout is None else min(timeout, remaining)
            log = Path(output) / command["log"]
            env = {**os.environ, **command["env"]} if command["env"] else None
            step = {"title": shlex.join(argv), "status": "failed"}
            steps.append(step)
            port = command["ready_tcp_port"]
            if port is not None and listening(port):
                # Readiness would then be another socket's: the host would run its client
                # against whatever holds the port. Nothing is started.
                step["error"] = f"TCP port {port} already listens before {argv[0]} starts"
                raise _watchdog.StageFailure(step["error"])
            # A port condition, not tool knowledge: the host polls stdout for this line.
            ready = None if port is None else (lambda port=port: announce_ready(port))
            try:
                result = _watchdog.run_command(argv, timeout, log, monitor, env=env, cwd=command["cwd"],
                                               unset_env=command["unset_env"], ready=ready)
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
                _watchdog.write_json(Path(output) / command["result"], result)
        if budget is not None and time.monotonic() - started > budget:
            raise _watchdog.StageFailure(f"Stage {stage} exceeded its {budget:g} s budget", "timeout")
    except Exception as exc:
        exc.launched = (result, steps, returned, truncated)
        raise
    return result, steps, returned, truncated


def run(argv, lease):
    """The launch of ``argv`` (``launch <stage>``) under the armed lease; the stage's exit code."""
    if len(argv) != 2 or argv[0] != "launch":
        _watchdog.print_reply({"status": "refused", "error": "usage: launcher.py launch <stage>", "lease": lease})
        return 2
    stage = argv[1]
    try:
        plan = read_plan(stage)
    except _watchdog.StageFailure as exc:
        # Refused, or interrupted while the plan was read: nothing written, nothing started.
        _watchdog.print_reply({"stage": stage, "status": exc.status, "error": str(exc), "lease": lease})
        return 2 if isinstance(exc, _watchdog.Refused) else 1
    launched = [({}, [], {}, False)]

    def body(monitor, directory):
        try:
            launched[0] = launch(stage, plan, monitor, directory)
        except Exception as exc:
            launched[0] = getattr(exc, "launched", launched[0])
            raise
        return launched[0][0]

    def reply(result):
        # The reply adds what the host shows and parses; the stage file stays the document.
        _, steps, returned, truncated = launched[0]
        value = {**result, "steps": steps}
        if returned:
            value["output"] = returned
        if truncated:
            value["truncated"] = True
        return value

    # A plain run (monitored: false) has no baseline gate and no monitor, and writes nothing under the output.
    return _watchdog.run_stage(stage, plan["output"], body, lease=lease, monitored=plan["monitored"], rotate=True,
                               writes=plan["monitored"], max_temp_mc=plan["max_temp_mc"],
                               extra={key: plan[key] for key in ("budget_seconds", "host_verdict")
                                      if plan[key] is not None},
                               reply=reply)


def main(argv=None):
    """Run ``launch <stage>`` with the stop handlers installed and the stdout lease armed."""
    return _watchdog.serve(sys.argv[1:] if argv is None else list(argv), run)


if __name__ == "__main__":
    # The host reads exit 255 as a lost SSH connection: only 0, 1 and 2 leave the launcher.
    code = main()
    sys.exit(code if code in (0, 1, 2) else 1)
