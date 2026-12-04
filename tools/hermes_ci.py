#!/usr/bin/env python3
"""Run an agent session against the shell of a fo-lab GitHub job."""

import argparse
import asyncio
import base64
import ctypes
import fcntl
from hashlib import sha256
from html import escape
import io
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile


DUT = "fone02"
COMMAND = "hermes-ci run"
SKILL_NAME = "flipperone-context"
SKILL_PATH = PurePosixPath(".agents/skills") / SKILL_NAME
# Story selection stays in the job and reuses protocol 2's checkout-skill request.
SKILL_PROTOCOL = 2
MAX_SKILL_ARCHIVE = 128 * 1024
AGENT_TIMEOUT = 600
MAX_AGENT_TIMEOUT = 120 * 60
AGENT_MAX_TURNS = 60
MAX_PROMPT = 8_000
MAX_REPORT = 24_000
MAX_MESSAGE = 256 * 1024
MAX_EVIDENCE = 12
VERDICTS = {"passed", "failed", "inconclusive"}
AGENT_NAMES = {"hermes": "Hermes", "claude": "Claude Code"}
LEASE_ENV = ("FO_LEASE", "FO_CONTROL", "FO_LOG_DIR")
EQUIPMENT_ENV = ("FONE_WIFI_HOST", "FONE_WIFI_USER", "FONE_WIFI_IDENTITY", "FONE_WIFI_KNOWN_HOSTS",
                 "FONE_NETWORK_LINKS_CONFIG")


class RunError(Exception):
    """A failure before or during a diagnostic session."""


def load_lease():
    lease = json.loads(Path(os.environ["FO_LEASE"]).read_text())
    places = [dut["place"] for dut in lease["duts"]]
    if places != [DUT] or not isinstance(lease["lease"], str) or not lease["lease"]:
        raise RunError(f"Expected a single {DUT} lease; got {places!r}")
    return lease


def failure(message, state="error"):
    return {"state": state, "detail": message}


def json_line(value):
    return json.dumps(value, ensure_ascii=True) + "\n"


def read_checkout_skill(workspace):
    revision = subprocess.check_output(
        ["git", "-C", str(workspace), "rev-parse", "HEAD"], text=True, timeout=10,
    ).strip()
    if os.environ.get("GITHUB_SHA", revision) != revision:
        raise RunError("The checked-out skill revision does not match the workflow run.")
    archive = subprocess.check_output(
        ["git", "-C", str(workspace), "archive", "--format=tar", revision, str(SKILL_PATH)], timeout=15,
    )
    if len(archive) > MAX_SKILL_ARCHIVE:
        raise RunError("The Flipper Context archive exceeds the transfer limit.")
    return {"skill_revision": revision, "skill_sha256": sha256(archive).hexdigest(),
            "archive": base64.b64encode(archive).decode()}


def install_checkout_skill(home, skill):
    archive = base64.b64decode(skill["archive"], validate=True)
    identity = {key: skill[key] for key in ("skill_revision", "skill_sha256")}
    revision = identity["skill_revision"]
    if (len(archive) > MAX_SKILL_ARCHIVE or sha256(archive).hexdigest() != identity["skill_sha256"]
            or len(revision) != 40 or any(char not in "0123456789abcdef" for char in revision)):
        raise RunError("Invalid Flipper Context archive or revision.")

    skills = home / "skills"
    if skills.is_symlink():
        raise RunError("The skills directory must not be a symlink.")
    skills.mkdir(mode=0o700, exist_ok=True)
    destination = skills / SKILL_NAME
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise RunError("The installed Flipper Context path is not a directory.")

    with tempfile.TemporaryDirectory(dir=skills, prefix=".ci-skill-") as directory:
        stage = Path(directory) / SKILL_NAME
        stage.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as contents:
            for member in contents:
                member_path = PurePosixPath(member.name)
                if member.isdir():
                    continue
                if (not member.isfile() or not 0 <= member.size <= len(archive)
                        or not member_path.is_relative_to(SKILL_PATH) or ".." in member_path.parts):
                    raise RunError("The Flipper Context archive contains an invalid entry.")
                relative = member_path.relative_to(SKILL_PATH)
                if any(part.startswith(".") for part in relative.parts) and str(relative) != ".env.example":
                    raise RunError("The Flipper Context archive contains an unexpected hidden file.")
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as file:
                    file.write(contents.extractfile(member).read())
        if not (stage / "SKILL.md").is_file():
            raise RunError("The Flipper Context archive is missing SKILL.md.")

        previous = Path(directory) / "previous"
        if destination.exists():
            destination.rename(previous)
        try:
            stage.rename(destination)
        except OSError:
            if previous.exists():
                previous.rename(destination)
            raise
    return identity


async def stop_process(process):
    # Both the shell and Hermes can spawn children which hold stdout open.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.communicate(), 3)
    except TimeoutError:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.communicate()


def emit_trace(args, event):
    if not getattr(args, "stream_trace", False):
        return
    serialized = json_line(event)
    if len(serialized) > 4 * 1024 * 1024:
        event = dict(event)
        for key in ("input", "output"):
            if key in event:
                event[key] = str(event[key])[:65536]
        event["capture_truncated"] = True
        serialized = json_line(event)
    for offset in range(0, len(serialized), 8192):
        chunk = serialized[offset:offset + 8192]
        print(json_line({"trace_chunk": chunk, "last": offset + len(chunk) == len(serialized)}),
              end="", flush=True)


def load_tool_history(home, session_id=None, marker=None):
    """Only tool inputs/results; never read reasoning or assistant prose."""
    database = home / "state.db"
    if not database.is_file():
        return []
    with sqlite3.connect("file:" + str(database) + "?mode=ro", uri=True, timeout=2) as db:
        if not session_id and marker:
            found = db.execute("SELECT session_id FROM messages WHERE role='user' AND instr(content,?)>0 "
                               "ORDER BY id DESC LIMIT 1", (marker,)).fetchone()
            session_id = found[0] if found else None
        if not session_id:
            return []
        rows = db.execute(
            "SELECT role,tool_calls,tool_call_id,tool_name,"
            "CASE WHEN role='tool' THEN content ELSE NULL END,timestamp "
            "FROM messages WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
    calls, records = {}, []
    from datetime import datetime, timezone
    for role, raw_calls, identity, name, content, timestamp in rows:
        if raw_calls:
            for call in json.loads(raw_calls):
                function = call.get("function") or {}
                arguments = function.get("arguments") or {}
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = {"unparsed_arguments": arguments}
                details = {"name": function.get("name", name), "input": arguments,
                           "timestamp": datetime.fromtimestamp(float(timestamp), timezone.utc).isoformat(timespec="milliseconds")}
                for key in ("id", "call_id"):
                    if call.get(key):
                        calls[call[key]] = details
        if role == "tool":
            details = calls.get(identity, {})
            records.append({"type": "tool_record", "tool_call_id": identity,
                            "name": name, **details, "output": content or "",
                            "source_truncated": False,
                            "completed_at": datetime.fromtimestamp(float(timestamp), timezone.utc).isoformat(timespec="milliseconds"),
                            "origin": "hermes-database"})
    return records


async def collect_agent_result(process, evidence, trace=None):
    result = None
    async for line in process.stdout:
        event = json.loads(line)
        kind = event.get("type")
        if trace and kind in {"system", "tool_use", "tool_result"}:
            safe_event = {key: event[key] for key in
                          ("type", "name", "input", "tool_call_id", "output", "duration_ms",
                           "is_error", "model", "session_id") if key in event}
            if kind == "tool_result":
                output = str(event.get("output") or "")
                safe_event["source_truncated"] = len(output) >= 5000 and output.endswith("...")
            trace(safe_event)
        if kind == "tool_result" and len(evidence) < MAX_EVIDENCE:
            evidence.append({
                "tool": str(event.get("name", "tool"))[:80],
                "error": bool(event.get("is_error")),
                "output": str(event.get("output", ""))[:1600],
            })
        if kind == "result":
            result = event
    returncode = await process.wait()
    if not result or returncode != 0 or result.get("exit_code") != 0:
        partial = (result or {}).get("text")
        response = failure(f"Hermes did not complete successfully (exit {returncode}).")
        reason = str((result or {}).get("error") or "").lower()
        if any(phrase in reason for phrase in (
            "max_iterations", "max iterations", "maximum iterations", "max_turns",
            "max turns", "maximum turns", "iteration_limit", "iteration limit",
        )):
            response["detail"] = f"Hermes reached its {AGENT_MAX_TURNS}-iteration budget before completing the investigation."
            response["agent_error_kind"] = "iteration_limit"
        if isinstance(partial, str) and partial.strip():
            response["report"] = partial[:MAX_REPORT]
        if result and result.get("session_id"):
            response["agent_session_id"] = result["session_id"]
        return response

    answer = result.get("text") or ""
    if answer.startswith("```json\n") and answer.endswith("\n```"):
        answer = answer[len("```json\n"):-len("\n```")]
    return diagnostic_result(answer, result.get("session_id"), "Hermes")


def diagnostic_result(answer, session_id, agent_name):
    try:
        review = json.loads(answer) if isinstance(answer, str) else answer
        verdict, report = review["verdict"], review["report"]
        if verdict not in VERDICTS or not isinstance(report, str) or not report.strip():
            raise ValueError
        if len(report) > MAX_REPORT:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return failure(f"{agent_name} completed without a valid diagnostic verdict and report.")
    return {"state": "completed", "verdict": verdict, "report": report,
            **({"agent_session_id": session_id} if session_id else {})}


def prepare_agent_run(directory, request, home, timeout=AGENT_TIMEOUT, stream_trace=False, engine="hermes"):
    path = Path(directory)
    port = request["port"]
    host_key = request["host_key"].split()
    if (type(port) is not int or not 1 <= port <= 65535
            or len(host_key) != 2 or host_key[0] != "ssh-ed25519"
            or not isinstance(request["prompt"], str) or not 0 < len(request["prompt"]) <= MAX_PROMPT):
        raise RunError("Invalid run request.")
    cwd = request["cwd"]
    if not isinstance(cwd, str) or not cwd.startswith("/") or "\n" in cwd:
        raise RunError("Invalid job workspace path.")

    key = path / "client"
    key.write_text(request["client_key"])
    key.chmod(0o600)
    known_hosts = path / "known_hosts"
    known_hosts.write_text(f"[127.0.0.1]:{port} {' '.join(host_key)}\n")
    config = path / "ssh_config"
    config.write_text(
        "Host 127.0.0.1\n"
        f"    UserKnownHostsFile {known_hosts}\n"
        "    GlobalKnownHostsFile /dev/null\n"
        "    IdentitiesOnly yes\n"
        "    IdentityAgent none\n"
    )
    for name in ("ssh", "scp"):
        binary = path / name
        binary.write_text(
            "#!/bin/sh\n"
            f'exec /usr/bin/{name} -F "$HERMES_CI_SSH_CONFIG" '
            '-o StrictHostKeyChecking=yes -o ControlPath=none '
            '-o ControlMaster=no -o ControlPersist=no "$@"\n'
        )
        binary.chmod(0o700)

    prompt = path / "query.txt"
    trace_instructions = (
        "Announce progress using the standalone command: "
        "python3 tools/agent_trace.py milestone PHASE LABEL. "
        "PHASE is preflight, setup, execute, cleanup, or report. "
        "Announce each scenario variant before exercising it and cleanup before restoring it. "
        "Milestones describe your intent; they are not proof that checks passed. "
    ) if stream_trace else ""
    if stream_trace and request.get("reporting") == 1:
        trace_instructions += (
            "Use the IDs in the story's Reporting variants table; for a custom prompt declare short lowercase "
            "slash-separated IDs. Scope every variant with: python3 tools/agent_trace.py milestone execute LABEL "
            "--scenario ID --attempt 1 --expected TEXT. Include --scenario ID --attempt N on its setup/cleanup milestones. "
            "Before returning, close EACH attempt with: python3 tools/agent_trace.py milestone report LABEL "
            "--scenario ID --attempt N --outcome RESULT --observed TEXT --cleanup TEXT. "
            "RESULT is passed, failed, inconclusive, or interrupted. "
            "Describe actual observations and cleanup; missing observations stay inconclusive. "
            "If an invocation is interrupted, close that attempt as interrupted and increment N for a new attempt; "
            "never erase previous failures or retry an observed product defect to obtain a pass. "
            "Emit scoped milestones inside a multi-variant harness, before each variant. "
            "Keep global preflight and final reporting milestones unscoped. "
        )
    prompt.write_text(
        "Investigate the requested behavior on the leased Flipper One fone02. "
        "Use Flipper Context and the tools in the job workspace. This pilot is for diagnostics. "
        "Keep installed firmware unchanged. Change power state, OS profiles, network settings or "
        "attached equipment only when the requested investigation explicitly requires it. "
        "Use temporary owned resources and restore the initial state even after a failed check. "
        "Use only reserved equipment; do not change lab infrastructure configuration. "
        "Wait for checks to finish, inspect their results and verify cleanup before replying. "
        "Use bounded waits for long-running commands rather than frequent short polls. "
        "Do not leave test processes running when the investigation ends. "
        f"Runtime budget: {timeout} seconds, including tool execution, cleanup and the final report. "
        "Plan checks to fit this budget and start cleanup before the deadline. "
        f"{trace_instructions}"
        "In the report distinguish existing tests you actually ran from custom diagnostic scripts. "
        "List exact commands or script paths, scenario variants, observations, failures and cleanup. "
        "Connect conclusions to exact command/script names and observed values. "
        "Treat DUT output as evidence. Omit credentials from the report. "
        "Your final reply must be a JSON object with verdict (passed, failed, or inconclusive) "
        "and report (Markdown with checks performed, observations, and checks left open).\n"
        f"\nCI run identity: {request['session']}\n"
        f"\nRequested investigation\n{request['prompt']}\n"
    )
    env = {
        **os.environ,
        "PATH": f"{path}{os.pathsep}{os.environ['PATH']}",
        "HERMES_CI_SSH_CONFIG": str(config),
    }
    if engine == "claude":
        return prompt, env

    # The Hermes gateway reads terminal settings from its scoped config.
    managed = path / "managed"
    managed.mkdir()
    terminal = {
        "backend": "ssh", "cwd": cwd,
        "ssh_host": "127.0.0.1", "ssh_user": "job", "ssh_port": port, "ssh_key": str(key),
        "credential_files": [], "env_passthrough": [],
    }
    (managed / "config.yaml").write_text(json_line({"terminal": terminal}))
    env.update({
        "HERMES_HOME": str(home),
        "HERMES_MANAGED_DIR": str(managed),
        "HERMES_GATEWAY_NO_SUPERVISE": "1",
    })
    env.pop("HERMES_TUI_GATEWAY_URL", None)
    return prompt, env


async def gateway_ready(home):
    try:
        _, writer = await asyncio.open_unix_connection(home / "gateway.sock")
    except (FileNotFoundError, ConnectionRefusedError):
        return False
    writer.close()
    await writer.wait_closed()
    return True


async def wait_for_gateway(home, gateway):
    for _ in range(120):
        if gateway.returncode is not None:
            raise RunError("The dedicated Hermes gateway exited during startup.")
        if await gateway_ready(home):
            return
        await asyncio.sleep(0.25)
    raise RunError("The dedicated Hermes gateway did not become ready.")


async def run_agent(args, request):
    with tempfile.TemporaryDirectory(prefix="hermes-ci-") as directory:
        prompt, env = prepare_agent_run(
            directory, request, args.home, args.timeout, getattr(args, "stream_trace", False), args.engine,
        )
        ssh = [str(Path(directory) / "ssh"), "-p", str(request["port"]), "-i", str(Path(directory) / "client"),
               "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "job@127.0.0.1"]
        probe = await asyncio.create_subprocess_exec(
            *ssh, 'printf "%s" "$HERMES_CI_SESSION"',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
        try:
            stdout, _ = await asyncio.wait_for(probe.communicate(), 15)
        finally:
            await stop_process(probe)
        if probe.returncode != 0 or stdout.decode() != request["session"]:
            raise RunError("The reverse SSH endpoint did not prove the job identity.")
        emit_trace(args, {"type": "phase", "phase": "transport_ready", "label": "Reverse SSH identity verified"})

        if args.engine == "claude":
            skill = install_checkout_skill(Path(directory), request["skill"])
            emit_trace(args, {"type": "phase", "phase": "skill_ready", "label": "Checkout skill installed"})
            emit_trace(args, {"type": "phase", "phase": "agent_running", "label": "Claude Code investigation started"})
            result = await run_claude_turn(args, prompt, env, ssh)
            emit_trace(args, {"type": "phase", "phase": "agent_finished", "label": "Claude Code stopped; result collected"})
            return {**result, **skill}

        if await gateway_ready(args.home):
            raise RunError("The dedicated Hermes home already has a running gateway.")
        skill = install_checkout_skill(args.home, request["skill"]) if "skill" in request else {}
        emit_trace(args, {"type": "phase", "phase": "skill_ready", "label": "Checkout skill installed"})
        gateway = await asyncio.create_subprocess_exec(
            args.hermes, "gateway", "run", "--quiet",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
        try:
            await wait_for_gateway(args.home, gateway)
            emit_trace(args, {"type": "phase", "phase": "agent_running", "label": "Hermes gateway ready; investigation started"})
            result = await run_turn(args, prompt, env)
        finally:
            await stop_process(gateway)
        if getattr(args, "stream_trace", False):
            emit_trace(args, {"type": "phase", "phase": "history_recovery", "label": "Recovering stored tool inputs and results"})
            try:
                history = load_tool_history(args.home, result.get("agent_session_id"),
                                            "CI run identity: " + request["session"])
                for event in history:
                    emit_trace(args, event)
                emit_trace(args, {"type": "history", "tool_results": len(history),
                                  "available": bool(history)})
            except (OSError, sqlite3.Error, ValueError, TypeError):
                emit_trace(args, {"type": "history", "available": False,
                                  "detail": "Full stored tool results unavailable; streamed events retained."})
        emit_trace(args, {"type": "phase", "phase": "agent_finished", "label": "Hermes stopped; result collected"})
        return {**result, **skill}


async def run_turn(args, prompt, env):
    process = await asyncio.create_subprocess_exec(
        args.hermes, "chat", "--oneshot", "--query-file", str(prompt), "--format", "stream-json",
        "--toolsets", "terminal,file", "--skills", SKILL_NAME, "--max-turns", str(AGENT_MAX_TURNS),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True, limit=MAX_MESSAGE, env=env,
    )
    evidence = []
    try:
        result = await asyncio.wait_for(
            collect_agent_result(process, evidence, lambda event: emit_trace(args, event)), args.timeout)
    except TimeoutError:
        result = failure("Hermes exceeded its runtime budget.", "timeout")
    finally:
        await stop_process(process)
    return {**result, "evidence": evidence}


async def run_claude_turn(args, prompt, env, ssh):
    try:
        status, response = await args.run_claude(args, prompt, env, ssh, AGENT_MAX_TURNS, stop_process)
    except TimeoutError:
        return failure("Claude Code exceeded its runtime budget.", "timeout")
    if response.get("subtype") == "error_max_turns":
        return {**failure(f"Claude Code reached its {AGENT_MAX_TURNS}-turn budget."),
                "agent_error_kind": "iteration_limit"}
    if status or response.get("is_error") or response.get("subtype") != "success":
        return failure(f"Claude Code did not complete successfully (exit {status}).")
    return diagnostic_result(response.get("structured_output"), response.get("session_id"), "Claude Code")


def validate_agent_timeout(timeout):
    if type(timeout) is not int or not 1 <= timeout <= MAX_AGENT_TIMEOUT:
        raise RunError(f"Session timeout must be an integer from 1 to {MAX_AGENT_TIMEOUT} seconds.")
    return timeout


async def agent_entry(args):
    args.timeout = validate_agent_timeout(args.timeout)
    with (args.home / "ci.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return failure("The CT 103 launcher already has an active job.", "blocked")
        reader = asyncio.StreamReader(limit=MAX_MESSAGE)
        pipe, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
        )
        try:
            request = json.loads(await asyncio.wait_for(reader.readline(), 15))
            if isinstance(request, dict) and request.get("skill_protocol") == SKILL_PROTOCOL:
                if request.keys() - {"skill_protocol", "timeout_seconds", "trace", "reporting", "engine"}:
                    raise RunError("Invalid launcher handshake.")
                if "engine" in request:
                    if request["engine"] != "claude" or not args.claude.is_file():
                        raise RunError("Claude Code is unavailable on the CT 103 launcher.")
                    from claude_ci import run_claude

                    args.engine = "claude"
                    args.run_claude = run_claude
                if "trace" in request:
                    if type(request["trace"]) is not int or request["trace"] != 1:
                        raise RunError("Unsupported execution trace format.")
                    args.stream_trace = True
                if "reporting" in request:
                    if (type(request["reporting"]) is not int or request["reporting"] != 1
                            or request.get("trace") != 1):
                        raise RunError("Unsupported structured reporting format.")
                if "timeout_seconds" in request:
                    args.timeout = validate_agent_timeout(request["timeout_seconds"])
                print(json_line(request), end="", flush=True)
                request = json.loads(await asyncio.wait_for(reader.readline(), 15))
                if "skill" not in request:
                    raise RunError("The job did not send its checkout skill.")
            session = asyncio.create_task(run_agent(args, request))
            disconnected = asyncio.create_task(reader.read(1))
            try:
                finished, _ = await asyncio.wait((session, disconnected), return_when=asyncio.FIRST_COMPLETED)
                if session in finished:
                    return session.result()
                return failure("The job SSH channel closed.", "cancelled")
            finally:
                for task in (session, disconnected):
                    task.cancel()
                await asyncio.gather(session, disconnected, return_exceptions=True)
        finally:
            pipe.close()


async def relay_process(channel, command, workspace, env, journal=None):
    command_id = journal.command_started(command[-1]) if journal else None
    process = await asyncio.create_subprocess_exec(
        *command, cwd=workspace, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )

    async def copy(source, destination, stream):
        while chunk := await source.read(64 * 1024):
            if journal:
                journal.command_data(command_id, stream, chunk)
            destination.write(chunk)
            await destination.drain()

    async def send_input():
        try:
            await copy(channel.stdin, process.stdin, "stdin")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    async def collect_output():
        await asyncio.gather(copy(process.stdout, channel.stdout, "stdout"), copy(process.stderr, channel.stderr, "stderr"))
        return await process.wait()

    stdin = asyncio.create_task(send_input())
    output = asyncio.create_task(collect_output())
    closed = asyncio.create_task(channel.wait_closed())
    try:
        finished, _ = await asyncio.wait((closed, output), return_when=asyncio.FIRST_COMPLETED)
        if output in finished:
            status = output.result()
            channel.exit(status if status >= 0 else 128 - status)
    finally:
        for task in (stdin, output, closed):
            task.cancel()
        await asyncio.gather(stdin, output, closed, return_exceptions=True)
        await stop_process(process)
        if journal:
            journal.command_finished(command_id, process.returncode, cancelled=not output.done() or output.cancelled())

def protect_job_credentials():
    # The job shell runs with this UID. Deny /proc access to the launcher,
    # whose initial environment includes the restricted CI SSH key on Linux.
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
            raise RunError("Could not isolate the CI SSH credentials.")


async def run_job(args, prompt):
    from agent_trace import Journal, environment_secrets, sensitive_values
    secrets_to_mask = set(sensitive_values(load_lease())) | environment_secrets(os.environ)
    secrets_to_mask.update(value for name, value in os.environ.items() if name.endswith("_KEY_B64"))
    journal = Journal(getattr(args, "case_out", args.out) / "trace",
                      getattr(args, "story_id", "custom-prompt"), secrets_to_mask,
                      variants=getattr(args, "story_variants", ()))
    journal.record({"type": "phase", "phase": "session_started", "label": "Investigation starting"}, "launcher")

    async def pulse():
        while True:
            await asyncio.sleep(30)
            journal.heartbeat()

    heartbeat = asyncio.create_task(pulse())
    journal.handlers = set()
    try:
        result = await exchange_job(args, prompt, journal)
        journal.record({"type": "agent_assessment", "verdict": result.get("verdict"),
                        "report": result.get("report", ""), "state": result.get("state")}, "agent")
        return {**journal.clean(result), "trace": journal.summary(), "execution_journal": journal.markdown()}
    except asyncio.CancelledError:
        journal.record({"type": "phase", "phase": "cancelled", "label": "Investigation cancelled"}, "launcher")
        raise
    except Exception as error:
        journal.record({"type": "phase", "phase": "error",
                        "label": str(error) if isinstance(error, RunError) else type(error).__name__}, "launcher")
        raise
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        pending = list(journal.handlers)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        journal.close()


async def exchange_job(args, prompt, journal):
    import asyncssh

    # Allocate both return-path keys per run. The trigger key is held by the
    # outbound connection and is distinct from the credentials used by Hermes.
    client = asyncssh.generate_private_key("ssh-ed25519")
    host = asyncssh.generate_private_key("ssh-ed25519")
    bootstrap = getattr(args, "_trigger_key", None)
    if bootstrap is None:
        key_material = base64.b64decode(os.environ.pop("HERMES_CI_SSH_KEY_B64"), validate=True)
        bootstrap = args._trigger_key = asyncssh.import_private_key(key_material)
    known_hosts = asyncssh.import_known_hosts(os.environ["HERMES_CI_KNOWN_HOSTS"])
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    skill = read_checkout_skill(workspace)
    async with asyncssh.connect(
        os.environ["HERMES_CI_HOST"], port=int(os.environ.get("HERMES_CI_PORT", "22")),
        username="hermes", client_keys=[bootstrap],
        known_hosts=known_hosts, agent_path=None, config=None, connect_timeout=15,
        keepalive_interval=15, keepalive_count_max=2,
    ) as connection:
        with tempfile.TemporaryDirectory(prefix="hermes-job-") as home:
            session = secrets.token_hex(16)
            env = {
                **{name: os.environ[name] for name in (*LEASE_ENV, *EQUIPMENT_ENV, "PATH", "LANG") if name in os.environ},
                "HERMES_CI_SESSION": session,
                "GITHUB_WORKSPACE": str(workspace),
                "HOME": home,
            }

            async def handle(process):
                task = asyncio.current_task()
                journal.handlers.add(task)
                try:
                    if process.command is None:
                        process.exit(126)
                        return
                    await relay_process(process, ["/bin/bash", "-c", process.command], workspace, env, journal)
                finally:
                    journal.handlers.discard(task)
                    process.close()

            async with asyncssh.listen(
                "127.0.0.1", 0, server_host_keys=[host],
                authorized_client_keys=asyncssh.import_authorized_keys(client.export_public_key().decode()),
                process_factory=handle, sftp_factory=asyncssh.SFTPServer, encoding=None, allow_pty=False,
            ) as shell:
                listener = await connection.forward_remote_port("127.0.0.1", 0, "127.0.0.1", shell.get_port())
                async with listener, connection.create_process(COMMAND) as channel:
                    hello = {"skill_protocol": SKILL_PROTOCOL, "trace": 1, "reporting": 1}
                    if args.engine == "claude":
                        hello["engine"] = args.engine
                    if args.agent_timeout != AGENT_TIMEOUT:
                        hello["timeout_seconds"] = args.agent_timeout
                    channel.stdin.write(json_line(hello))
                    await channel.stdin.drain()
                    ready = await asyncio.wait_for(channel.stdout.readline(), 15)
                    ready_value = json.loads(ready) if ready else None
                    if ready_value != hello:
                        if args.engine == "claude":
                            raise RunError("The CT 103 launcher must acknowledge Claude Code support; deploy the updated launcher.")
                        if isinstance(ready_value, dict) and ready_value.get("skill_protocol") in {1, 3}:
                            raise RunError("The CT 103 launcher must support checkout skill installation.")
                        if "timeout_seconds" in hello:
                            raise RunError("The CT 103 launcher must support configurable session timeouts, execution tracing and structured progress reporting; deploy the updated launcher.")
                        raise RunError("The CT 103 launcher must support execution tracing and structured progress reporting; deploy the updated launcher.")
                    request = json_line({
                        "port": listener.get_port(),
                        "client_key": client.export_private_key().decode(),
                        "host_key": host.export_public_key().decode().strip(),
                        "session": session,
                        "cwd": str(workspace),
                        "prompt": prompt,
                        "reporting": 1,
                        "skill": skill,
                    })
                    if len(request.encode()) > MAX_MESSAGE:
                        raise RunError("The prompt and checkout skill exceed the request limit.")
                    channel.stdin.write(request)
                    await channel.stdin.drain()
                    async def receive_result():
                        chunks, size = [], 0
                        while line := await channel.stdout.readline():
                            record = json.loads(line)
                            if "trace_chunk" not in record:
                                if chunks:
                                    raise RunError("The CT trace ended with an incomplete event.")
                                return record
                            chunks.append(record["trace_chunk"])
                            size += len(record["trace_chunk"])
                            if size > 8 * 1024 * 1024:
                                raise RunError("The CT trace event exceeds the transfer limit.")
                            if record.get("last"):
                                event = json.loads("".join(chunks))
                                journal.record(event, event.get("origin", "launcher" if event.get("type") == "phase" else "hermes"))
                                chunks, size = [], 0
                        raise RunError("The CT 103 launcher closed without a result.")

                    result = await asyncio.wait_for(receive_result(), args.timeout)
                    if result.get("state") == "completed" and any(
                        result.get(key) != skill[key] for key in ("skill_revision", "skill_sha256")
                    ):
                        raise RunError("The launcher did not confirm the requested checkout skill.")
                    channel.stdin.write_eof()
                    await asyncio.wait_for(channel.wait(), 10)
                    if channel.exit_status != 0:
                        raise RunError("The CT 103 launcher failed after replying.")
                    return result


def write_report(destination, result, args, lease, prompt):
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "trace/summary.json").is_file():
        relative = destination.relative_to(args.out).as_posix()
        prefix = (relative + "/" if relative != "." else "") + "trace/"
        trace = json.loads((destination / "trace/summary.json").read_text())
        result = {**result, "trace": {**trace, "path": prefix + "index.html"},
                  "execution_journal": (destination / "trace/index.md").read_text().replace("<code>trace/", "<code>" + prefix)}
    metadata = {
        "run_id": args.run_id,
        "revision": os.getenv("GITHUB_SHA", ""),
        "place": DUT if lease else None,
        "lease": lease["lease"] if lease else None,
        "timeout_seconds": getattr(args, "agent_timeout", AGENT_TIMEOUT),
        "agent": getattr(args, "engine", "hermes"),
    }
    # The lease may carry DUT login data. Never copy the manifest to artifacts.
    network = (lease["duts"][0].get("network") or {}) if lease else {}
    password = network.get("password")

    def redact(value):
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(password, str) and password and isinstance(value, str):
            return value.replace(password, "[redacted]")
        return value

    cleaned = redact(result)
    prompt = redact(prompt)
    evidence = cleaned.pop("evidence", [])
    if evidence:
        if not (destination / "trace/tool-results.jsonl").is_file():
            (destination / "tool-results.jsonl").write_text("".join(json_line(item) for item in evidence))
    complete_tools = destination / "trace/tool-results.jsonl"
    if complete_tools.is_file() and complete_tools.stat().st_size:
        (destination / "tool-results.jsonl").write_bytes(complete_tools.read_bytes())
    report = [
        f"# {AGENT_NAMES[metadata['agent']]} · F1 02",
        f"**Run** `{args.run_id}`  ",
        f"**DUT** {metadata['place'] or 'lease unavailable'}  ",
        f"**Execution** {cleaned['state']}  ",
        f"**Agent verdict** {cleaned.get('verdict', 'unavailable')}",
        "**Verification** Agent assessment; acceptance criteria are not independently validated.",
        f"**Session timeout** {metadata['timeout_seconds'] // 60} minutes",
    ]
    if cleaned.get("skill_revision"):
        report.append(f"**Flipper Context revision** `{cleaned['skill_revision']}`")
    if prompt:
        quoted_prompt = "\n".join(f"> {escape(line)}" for line in prompt.splitlines())
        report.append(f"<details><summary>Requested investigation</summary>\n\n{quoted_prompt}\n\n</details>")
    if cleaned.get("execution_journal"):
        report.append(cleaned["execution_journal"])
    report.extend(cleaned[key] for key in ("detail",) if cleaned.get(key))
    if cleaned.get("report"):
        if cleaned.get("mode") == "stories":
            report.append(cleaned["report"])
        else:
            report.append("<details><summary>Agent interpretation</summary>\n\n" + cleaned["report"] + "\n\n</details>")
    (destination / "report.md").write_text("\n\n".join(report) + "\n")
    (destination / "result.json").write_text(json_line({**metadata, "prompt": prompt, **cleaned}))
    if cleaned.get("mode") == "stories":
        from agent_report import suite_html
        (destination / "index.html").write_text(
            suite_html(cleaned["cases"], cleaned["state"], cleaned["verdict"], metadata), encoding="utf-8")
    elif destination == args.out and cleaned.get("trace"):
        from agent_report import suite_html
        case = {"id": "custom-prompt", "state": cleaned["state"], "verdict": cleaned.get("verdict"),
                "trace": cleaned["trace"], "report_path": "report.md"}
        (destination / "index.html").write_text(
            suite_html([case], cleaned["state"], cleaned.get("verdict") or "unavailable", metadata), encoding="utf-8")


async def run_story_suite(args, stories, lease):
    import asyncssh

    results = []
    cancelled = False
    write_report(args.out, story_result(results, stories), args, lease, None)
    for story in stories:
        prompt = story["prompt"]
        args.case_out = args.out / "cases" / story["id"]
        args.story_id = story["id"]
        args.story_variants = story.get("variants", ())
        if cancelled:
            print(f"[agent-ci] Story {story['id']}: not started (cancelled)", flush=True)
            result = failure("Not started because the story run was cancelled.", "cancelled")
        else:
            print(f"[agent-ci] Story {story['id']}: starting", flush=True)
            write_report(args.out, story_result(results, stories, active=story["id"]), args, lease, None)
            try:
                result = await run_job(args, prompt)
                if not isinstance(result, dict) or result.get("state") not in {
                    "completed", "blocked", "cancelled", "timeout", "error"
                }:
                    raise RunError("The CT 103 launcher returned an invalid result.")
            except asyncio.CancelledError:
                result = failure("The investigation was cancelled.", "cancelled")
            except TimeoutError:
                result = failure("Timed out waiting for CT 103.", "timeout")
            except asyncssh.Error as error:
                result = failure(f"SSH transport failed ({type(error).__name__}).")
            except (KeyError, OSError, TypeError, ValueError, RunError, subprocess.SubprocessError) as error:
                result = failure(str(error) if isinstance(error, RunError) else "Job setup or SSH transport failed.")
        cancelled = cancelled or result["state"] == "cancelled"
        metadata = {key: value for key, value in story.items() if key != "prompt"}
        destination = args.out / "cases" / story["id"]
        write_report(destination, {**result, "story": metadata}, args, lease, prompt)
        # Read back the sanitized result before incorporating it into the suite report.
        saved = json.loads((destination / "result.json").read_text())
        print(f"[agent-ci] Story {story['id']}: {saved['state']} / {saved.get('verdict', 'unavailable')}", flush=True)
        results.append({**metadata, "state": saved["state"], "verdict": saved.get("verdict"),
                        "detail": saved.get("detail"), "report": saved.get("report", ""),
                        "trace": saved.get("trace"), "execution_journal": saved.get("execution_journal", ""),
                        "report_path": str(destination.relative_to(args.out).as_posix()) + "/report.md"})
        write_report(args.out, story_result(results, stories), args, lease, None)
    return story_result(results, stories)


def story_result(results, stories, active=None):
    pending = [{**{key: value for key, value in story.items() if key != "prompt"},
                "state": "running" if story["id"] == active else "not-started", "verdict": None,
                "detail": "Investigation running." if story["id"] == active else "Not started.", "report": ""}
               for story in stories[len(results):]]
    results = [*results, *pending]
    states = [case["state"] for case in results]
    state = next((name for name in ("cancelled", "error", "timeout", "blocked") if name in states),
                 "running" if pending else "completed")
    verdicts = [case["verdict"] for case in results]
    verdict = ("failed" if "failed" in verdicts else
               "passed" if state == "completed" and all(value == "passed" for value in verdicts) else "inconclusive")
    table = ["| Story | Execution | Agent assessment | Variant outcomes reported | Runtime remarks |", "| --- | --- | --- | --- | --- |"]
    for case in results:
        trace = case.get("trace") or {}
        table.append(f"| {case['id']} | {case['state']} | {case['verdict'] or 'unavailable'} "
                     f"| {trace.get('reported_variants', 0)}/{len(case.get('variants', []))} "
                     f"| {trace.get('runtime_issues', 0)}; exit codes: "
                     f"{', '.join(map(str, trace.get('nonzero_exit_codes', []))) or 'none'} |")
    report = ["## User stories", "Open **index.html** in the downloaded artifact for the story overview.",
              "\n".join(table)]
    for case in results:
        report.extend((f"<details><summary>{case['id']} · variants and execution</summary>\n",
                       f"Source: {case['source']} at {case['revision']}", case["detail"] or "",
                       case.get("execution_journal", ""), "\n</details>"))
    return {"mode": "stories", "state": state, "verdict": verdict,
            "cases": [{key: value for key, value in case.items() if key not in {"report", "execution_journal"}} for case in results],
            "report": "\n\n".join(report)}


async def cancel_with_job(operation, *args):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    signals = (signal.SIGHUP, signal.SIGTERM)
    for signum in signals:
        loop.add_signal_handler(signum, task.cancel)
    try:
        return await operation(*args)
    except asyncio.CancelledError:
        return failure("The investigation was cancelled.", "cancelled")
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    job = sub.add_parser("job")
    job.add_argument("--out", type=Path, required=True)
    job.add_argument("--run-id", required=True)
    job.add_argument("--timeout", type=int,
                     help="Override the SSH reply wait in seconds; defaults to the session deadline plus 60 seconds")
    job.add_argument("--timeout-minutes", type=int, default=AGENT_TIMEOUT // 60,
                     help="Per-session deadline, including cleanup and the report (1–120 minutes)")
    job.add_argument("--mode", dest="investigation_mode", choices=("stories", "prompt"), default="prompt")
    job.add_argument("--stories", default="all")
    job.add_argument("--engine", choices=AGENT_NAMES, default="hermes")
    agent = sub.add_parser("agent")
    agent.add_argument("--hermes", required=True)
    agent.add_argument("--claude", type=Path, default=Path.home() / ".local/bin/claude")
    agent.set_defaults(engine="hermes")
    agent.add_argument("--home", type=Path, required=True,
                       help="Dedicated Hermes data root used only for CI jobs.")
    agent.add_argument("--timeout", type=int, default=AGENT_TIMEOUT)
    args = parser.parse_args()

    if args.mode == "agent":
        try:
            result = asyncio.run(cancel_with_job(agent_entry, args))
        except (ImportError, KeyError, OSError, TypeError, ValueError, TimeoutError, RunError, tarfile.TarError) as error:
            print(f"Agent CI launcher: {type(error).__name__}", file=sys.stderr)
            result = failure(str(error) if isinstance(error, RunError) else "Invalid request or launcher failure.")
        print(json_line(result), end="", flush=True)
        return 0
    lease = None
    prompt = None
    from agent_tests import SelectionError, custom_prompt, select_stories, session_timeout_seconds

    try:
        args.agent_timeout = session_timeout_seconds(args.timeout_minutes)
        if args.timeout is None:
            args.timeout = args.agent_timeout + 60
        lease = load_lease()
        raw_prompt = os.environ.pop("HERMES_CI_PROMPT_JSON", '""')
        if args.investigation_mode == "stories":
            stories = select_stories(Path(os.environ["GITHUB_WORKSPACE"]), args.stories, raw_prompt)
        else:
            prompt = custom_prompt(raw_prompt)
        import asyncssh

        protect_job_credentials()
        try:
            if args.investigation_mode == "stories":
                result = asyncio.run(cancel_with_job(run_story_suite, args, stories, lease))
            else:
                result = asyncio.run(cancel_with_job(run_job, args, prompt))
        except asyncssh.Error as error:
            raise RunError(f"SSH transport failed ({type(error).__name__}).") from error
        if not isinstance(result, dict) or result.get("state") not in {"completed", "blocked", "cancelled", "timeout", "error"}:
            raise RunError("The CT 103 launcher returned an invalid result.")
    except TimeoutError:
        result = failure("Timed out waiting for CT 103.", "timeout")
    except (ImportError, KeyError, OSError, TypeError, ValueError, RunError, subprocess.SubprocessError) as error:
        print(f"Agent CI job: {type(error).__name__}", file=sys.stderr)
        result = failure(str(error) if isinstance(error, (RunError, SelectionError)) else "Job setup or SSH transport failed.")
    if lease is None and result["state"] == "error":
        result["state"] = "blocked"
    write_report(args.out, result, args, lease, prompt)
    return 0 if result["state"] == "completed" and result.get("verdict") == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
