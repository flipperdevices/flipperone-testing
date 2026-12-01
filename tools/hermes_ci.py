#!/usr/bin/env python3
"""Run one Hermes session against the shell of a fo-lab GitHub job."""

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
        raise RunError("The Hermes skills directory must not be a symlink.")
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


async def collect_agent_result(process, evidence):
    result = None
    async for line in process.stdout:
        event = json.loads(line)
        kind = event.get("type")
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
        return response

    answer = result.get("text") or ""
    if answer.startswith("```json\n") and answer.endswith("\n```"):
        answer = answer[len("```json\n"):-len("\n```")]
    try:
        review = json.loads(answer)
        verdict, report = review["verdict"], review["report"]
        if verdict not in VERDICTS or not isinstance(report, str) or not report.strip():
            raise ValueError
        if len(report) > MAX_REPORT:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return failure("Hermes completed without a valid diagnostic verdict and report.")
    return {"state": "completed", "verdict": verdict, "report": report}


def prepare_agent_run(directory, request, home, timeout=AGENT_TIMEOUT):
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
        "Treat DUT output as evidence. Omit credentials from the report. "
        "Your final reply must be a JSON object with verdict (passed, failed, or inconclusive) "
        "and report (Markdown with checks performed, observations, and checks left open).\n"
        f"\nRequested investigation\n{request['prompt']}\n"
    )
    # The gateway resolves terminal settings from its scoped config rather
    # than the one-shot client's environment.
    managed = path / "managed"
    managed.mkdir()
    terminal = {
        "backend": "ssh", "cwd": cwd,
        "ssh_host": "127.0.0.1", "ssh_user": "job", "ssh_port": port, "ssh_key": str(key),
        "credential_files": [], "env_passthrough": [],
    }
    (managed / "config.yaml").write_text(json_line({"terminal": terminal}))
    env = {
        **os.environ,
        "PATH": f"{path}{os.pathsep}{os.environ['PATH']}",
        "HERMES_HOME": str(home),
        "HERMES_MANAGED_DIR": str(managed),
        "HERMES_GATEWAY_NO_SUPERVISE": "1",
        "HERMES_CI_SSH_CONFIG": str(config),
    }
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
        prompt, env = prepare_agent_run(directory, request, args.home, args.timeout)
        probe = await asyncio.create_subprocess_exec(
            str(Path(directory) / "ssh"), "-p", str(request["port"]), "-i", str(Path(directory) / "client"),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "job@127.0.0.1",
            'printf "%s" "$HERMES_CI_SESSION"',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
        try:
            stdout, _ = await asyncio.wait_for(probe.communicate(), 15)
        finally:
            await stop_process(probe)
        if probe.returncode != 0 or stdout.decode() != request["session"]:
            raise RunError("The reverse SSH endpoint did not prove the job identity.")

        if await gateway_ready(args.home):
            raise RunError("The dedicated Hermes home already has a running gateway.")
        skill = install_checkout_skill(args.home, request["skill"]) if "skill" in request else {}
        gateway = await asyncio.create_subprocess_exec(
            args.hermes, "gateway", "run", "--quiet",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
        try:
            await wait_for_gateway(args.home, gateway)
            return {**await run_turn(args, prompt, env), **skill}
        finally:
            await stop_process(gateway)


async def run_turn(args, prompt, env):
    process = await asyncio.create_subprocess_exec(
        args.hermes, "chat", "--oneshot", "--query-file", str(prompt), "--format", "stream-json",
        "--toolsets", "terminal,file", "--skills", SKILL_NAME, "--max-turns", str(AGENT_MAX_TURNS),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True, limit=MAX_MESSAGE, env=env,
    )
    evidence = []
    try:
        result = await asyncio.wait_for(collect_agent_result(process, evidence), args.timeout)
    except TimeoutError:
        result = failure("Hermes exceeded its runtime budget.", "timeout")
    finally:
        await stop_process(process)
    return {**result, "evidence": evidence}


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
            return failure("The dedicated Hermes profile already has an active job.", "blocked")
        reader = asyncio.StreamReader(limit=MAX_MESSAGE)
        pipe, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
        )
        try:
            request = json.loads(await asyncio.wait_for(reader.readline(), 15))
            if isinstance(request, dict) and request.get("skill_protocol") == SKILL_PROTOCOL:
                if request.keys() - {"skill_protocol", "timeout_seconds"}:
                    raise RunError("Invalid launcher handshake.")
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


async def relay_process(channel, command, workspace, env):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=workspace, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )

    async def copy(source, destination):
        while chunk := await source.read(64 * 1024):
            destination.write(chunk)
            await destination.drain()

    async def send_input():
        try:
            await copy(channel.stdin, process.stdin)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    async def collect_output():
        await asyncio.gather(copy(process.stdout, channel.stdout), copy(process.stderr, channel.stderr))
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

def protect_job_credentials():
    # The job shell runs with this UID. Deny /proc access to the launcher,
    # whose initial environment includes the restricted CI SSH key on Linux.
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
            raise RunError("Could not isolate the CI SSH credentials.")


async def run_job(args, prompt):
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
                if process.command is None:
                    process.exit(126)
                    return
                await relay_process(process, ["/bin/bash", "-c", process.command], workspace, env)

            async with asyncssh.listen(
                "127.0.0.1", 0, server_host_keys=[host],
                authorized_client_keys=asyncssh.import_authorized_keys(client.export_public_key().decode()),
                process_factory=handle, sftp_factory=asyncssh.SFTPServer, encoding=None, allow_pty=False,
            ) as shell:
                listener = await connection.forward_remote_port("127.0.0.1", 0, "127.0.0.1", shell.get_port())
                async with listener, connection.create_process(COMMAND) as channel:
                    hello = {"skill_protocol": SKILL_PROTOCOL}
                    if args.agent_timeout != AGENT_TIMEOUT:
                        hello["timeout_seconds"] = args.agent_timeout
                    channel.stdin.write(json_line(hello))
                    await channel.stdin.drain()
                    ready = await asyncio.wait_for(channel.stdout.readline(), 15)
                    if not ready or json.loads(ready) != hello:
                        if "timeout_seconds" in hello:
                            raise RunError("The CT 103 launcher must support configurable session timeouts; deploy the updated launcher.")
                        raise RunError("The CT 103 launcher must support checkout skill installation.")
                    request = json_line({
                        "port": listener.get_port(),
                        "client_key": client.export_private_key().decode(),
                        "host_key": host.export_public_key().decode().strip(),
                        "session": session,
                        "cwd": str(workspace),
                        "prompt": prompt,
                        "skill": skill,
                    })
                    if len(request.encode()) > MAX_MESSAGE:
                        raise RunError("The prompt and checkout skill exceed the request limit.")
                    channel.stdin.write(request)
                    await channel.stdin.drain()
                    reply = await asyncio.wait_for(channel.stdout.readline(), args.timeout)
                    if not reply:
                        raise RunError("The CT 103 launcher closed without a result.")
                    result = json.loads(reply)
                    if result.get("state") == "completed" and any(
                        result.get(key) != skill[key] for key in ("skill_revision", "skill_sha256")
                    ):
                        raise RunError("Hermes did not confirm the requested checkout skill.")
                    channel.stdin.write_eof()
                    await asyncio.wait_for(channel.wait(), 10)
                    if channel.exit_status != 0:
                        raise RunError("The CT 103 launcher failed after replying.")
                    return result


def write_report(destination, result, args, lease, prompt):
    destination.mkdir(parents=True, exist_ok=True)
    metadata = {
        "run_id": args.run_id,
        "revision": os.getenv("GITHUB_SHA", ""),
        "place": DUT if lease else None,
        "lease": lease["lease"] if lease else None,
        "timeout_seconds": getattr(args, "agent_timeout", AGENT_TIMEOUT),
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
        (destination / "tool-results.jsonl").write_text("".join(json_line(item) for item in evidence))
    report = [
        "# Hermes · F1 02",
        f"**Run** `{args.run_id}`  ",
        f"**DUT** {metadata['place'] or 'lease unavailable'}  ",
        f"**Execution** {cleaned['state']}  ",
        f"**Verdict** {cleaned.get('verdict', 'unavailable')}",
        f"**Session timeout** {metadata['timeout_seconds'] // 60} minutes",
    ]
    if cleaned.get("skill_revision"):
        report.append(f"**Flipper Context revision** `{cleaned['skill_revision']}`")
    if prompt:
        quoted_prompt = "\n".join(f"> {escape(line)}" for line in prompt.splitlines())
        report.append(f"## Requested investigation\n\n{quoted_prompt}")
    report.extend(cleaned[key] for key in ("detail", "report") if cleaned.get(key))
    (destination / "report.md").write_text("\n\n".join(report) + "\n")
    (destination / "result.json").write_text(json_line({**metadata, "prompt": prompt, **cleaned}))


async def run_story_suite(args, stories, lease):
    import asyncssh

    results = []
    cancelled = False
    write_report(args.out, story_result(results, stories), args, lease, None)
    for story in stories:
        prompt = story["prompt"]
        if cancelled:
            result = failure("Not started because the story run was cancelled.", "cancelled")
        else:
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
        results.append({**metadata, "state": saved["state"], "verdict": saved.get("verdict"),
                        "detail": saved.get("detail"), "report": saved.get("report", ""),
                        "report_path": str(destination.relative_to(args.out).as_posix()) + "/report.md"})
        write_report(args.out, story_result(results, stories), args, lease, None)
    return story_result(results, stories)


def story_result(results, stories):
    pending = [{**{key: value for key, value in story.items() if key != "prompt"},
                "state": "not-started", "verdict": None, "detail": "Not started.", "report": ""}
               for story in stories[len(results):]]
    results = [*results, *pending]
    states = [case["state"] for case in results]
    state = next((name for name in ("cancelled", "error", "timeout", "blocked") if name in states),
                 "running" if pending else "completed")
    verdicts = [case["verdict"] for case in results]
    verdict = ("failed" if "failed" in verdicts else
               "passed" if state == "completed" and all(value == "passed" for value in verdicts) else "inconclusive")
    table = ["| Story | Execution | Verdict |", "| --- | --- | --- |"]
    for case in results:
        table.append(f"| {case['id']} | {case['state']} | {case['verdict'] or 'unavailable'} |")
    report = ["## User stories", "\n".join(table)]
    for case in results:
        report.extend((f"## {case['id']}", f"Source: {case['source']} at {case['revision']}",
                       case["detail"] or "", case["report"]))
    return {"mode": "stories", "state": state, "verdict": verdict,
            "cases": [{key: value for key, value in case.items() if key != "report"} for case in results],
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
    agent = sub.add_parser("agent")
    agent.add_argument("--hermes", required=True)
    agent.add_argument("--home", type=Path, required=True,
                       help="Dedicated Hermes data root used only for CI jobs.")
    agent.add_argument("--timeout", type=int, default=AGENT_TIMEOUT)
    args = parser.parse_args()

    if args.mode == "agent":
        try:
            result = asyncio.run(cancel_with_job(agent_entry, args))
        except (KeyError, OSError, TypeError, ValueError, TimeoutError, RunError, tarfile.TarError) as error:
            print(f"Hermes CI launcher: {type(error).__name__}", file=sys.stderr)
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
        print(f"Hermes CI job: {type(error).__name__}", file=sys.stderr)
        result = failure(str(error) if isinstance(error, (RunError, SelectionError)) else "Job setup or SSH transport failed.")
    if lease is None and result["state"] == "error":
        result["state"] = "blocked"
    write_report(args.out, result, args, lease, prompt)
    return 0 if result["state"] == "completed" and result.get("verdict") == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
