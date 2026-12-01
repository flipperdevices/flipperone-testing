"""Exercise the job launcher, reverse SSH path, and report without a device."""

import asyncio
import base64
from hashlib import sha256
import io
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from runpy import run_path
import textwrap

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "tools/hermes_ci.py"
CI = run_path(str(SCRIPT))
RELAY = CI["relay_process"]


def prepare_job(directory, place="fone02"):
    lease = directory / "lease.json"
    lease.write_text(json.dumps({
        "lease": "test-lease",
        "duts": [{"place": place, "network": {"password": "simulated-dut-password"}}],
    }))
    return {
        **os.environ,
        "FO_LEASE": str(lease),
        "FO_CONTROL": str(directory / "control.sock"),
        "GITHUB_WORKSPACE": str(directory),
        "HERMES_CI_PROMPT_JSON": json.dumps("Inspect the running version.\n`false` and $(false) are text."),
        "GITHUB_TOKEN": "simulation-only-token",
    }


def make_skill_commit(directory):
    skill = directory / CI["SKILL_PATH"]
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Skill from the checkout\n")
    (skill / "references/capture.md").write_text("Capture the screen via MCU RPC.\n")
    stories = directory / "docs/agent-tests"
    stories.mkdir(parents=True)
    (stories / "client.md").write_text("# Check the Wi-Fi client\n")
    (stories / "ap.md").write_text("# Check the Wi-Fi access point\n")
    git = ["git", "-C", str(directory)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", ".agents", "docs/agent-tests"], check=True)
    subprocess.run([*git, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "Pin CI skill"], check=True)
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    # The transfer uses the committed tree even if a command altered the checkout.
    (skill / "SKILL.md").write_text("# Uncommitted copy\n")
    return revision


async def start_job(directory, env, timeout=40, mode="prompt", timeout_minutes=10):
    command = [sys.executable, str(SCRIPT), "job", "--out", str(directory / "report"),
               "--run-id", "173/2", "--mode", mode, "--timeout-minutes", str(timeout_minutes)]
    if timeout is not None:
        command.extend(["--timeout", str(timeout)])
    return await asyncio.create_subprocess_exec(
        *command,
        env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )


def test_different_dut_is_rejected_before_connecting(tmp_path):
    async def run():
        process = await start_job(tmp_path, prepare_job(tmp_path, place="fone01"))
        await asyncio.wait_for(process.communicate(), 10)
        return process.returncode

    assert asyncio.run(run()) == 1
    result = json.loads((tmp_path / "report/result.json").read_text())
    assert result["place"] is None
    assert result["state"] == "blocked"
    assert "Expected a single fone02 lease" in result["detail"]


@pytest.mark.parametrize(("scenario", "state", "code"), [
    ("passed", "completed", 0), ("failed", "completed", 1),
    ("invalid", "error", 1), ("timeout", "timeout", 1),
    ("cancel", "cancelled", 1), ("wrong-key", "error", 1), ("old-launcher", "error", 1),
    ("stories", "completed", 0), ("newer-launcher", "error", 1),
    ("custom-timeout", "completed", 0), ("stories-timeout", "completed", 0),
    ("fixed-timeout-launcher", "error", 1),
])
def test_reverse_ssh_session_reports_its_outcome(tmp_path, scenario, state, code):
    asyncssh = pytest.importorskip("asyncssh")
    env = prepare_job(tmp_path)
    env["GITHUB_SHA"] = make_skill_commit(tmp_path)
    stories_mode = scenario in {"stories", "stories-timeout"}
    custom_timeout = scenario in {"custom-timeout", "stories-timeout", "fixed-timeout-launcher"}
    if stories_mode:
        env["HERMES_CI_PROMPT_JSON"] = '""'
    env.update({"FONE_WIFI_HOST": "reserved-router", "FONE_NETWORK_LINKS_CONFIG": "/run/qa/topology.json",
                "FO_WIFI_SSH_KEY_B64": "simulation-only-setup-secret"})
    fake_hermes = tmp_path / "hermes"
    fake_hermes.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""\
        import json
        import os
        from pathlib import Path
        import subprocess
        import sys
        import time

        if sys.argv[1] == "gateway":
            skill = Path(os.environ["HERMES_HOME"]) / "skills/flipperone-context"
            assert (skill / "SKILL.md").read_text() == "# Skill from the checkout\\n"
            assert (skill / "references/capture.md").read_text() == "Capture the screen via MCU RPC.\\n"
            assert not (skill / "references/stale.md").exists()
            import socket
            sock = socket.socket(socket.AF_UNIX)
            path = str(Path(os.environ["HERMES_HOME"]) / "gateway.sock")
            sock.bind(path)
            sock.listen()
            while True:
                connection, _ = sock.accept()
                connection.close()

        prompt = Path(sys.argv[sys.argv.index("--query-file") + 1]).read_text()
        if {stories_mode!r}:
            assert "# Check the Wi-Fi " in prompt
        else:
            assert 'Inspect the running version.\\n`false` and $(false) are text.' in prompt
        assert 'flipperone-context' in sys.argv
        if {custom_timeout!r}:
            assert "Runtime budget: 2400 seconds" in prompt
        overlay = Path(os.environ["HERMES_MANAGED_DIR"]) / "config.yaml"
        terminal = json.loads(overlay.read_text())["terminal"]
        assert terminal["backend"] == "ssh"
        result = subprocess.run(
            ["ssh", "-o", "StrictHostKeyChecking=accept-new",
             "-p", str(terminal["ssh_port"]), "-i", terminal["ssh_key"],
             "job@127.0.0.1",
             'test -r "$FO_LEASE" && test -n "$FO_CONTROL" && '
             'test -z "$HERMES_CI_SSH_KEY_B64$GITHUB_TOKEN" && test "$PWD" = "$GITHUB_WORKSPACE" '
             '&& test -z "$FO_WIFI_SSH_KEY_B64" && test "$FONE_WIFI_HOST" = reserved-router '
             '&& test "$FONE_NETWORK_LINKS_CONFIG" = /run/qa/topology.json '
             '&& cat && printf "F1 02 diagnostic evidence"'],
            input="stdin works. ", text=True, capture_output=True, check=True, timeout=10,
        )
        print(json.dumps({{"type": "tool_result", "output": result.stdout}}), flush=True)
        if {scenario!r} in ("timeout", "cancel"):
            Path(__file__).with_suffix(".pid").write_text(str(os.getpid()))
            time.sleep(60)
        verdict = "passed" if {stories_mode!r} or {custom_timeout!r} else {scenario!r}
        answer = json.dumps({{"verdict": verdict, "report": result.stdout + " simulated-dut-password"}})
        print(json.dumps({{"type": "result", "exit_code": 0, "text": answer}}), flush=True)
    """))
    fake_hermes.chmod(0o700)

    class ForwardOnlyFromLoopback(asyncssh.SSHServer):
        def server_requested(self, listen_host, listen_port):
            return listen_host == "127.0.0.1" and listen_port == 0

    async def run():
        bootstrap_key = asyncssh.generate_private_key("ssh-ed25519")
        gateway_key = asyncssh.generate_private_key("ssh-ed25519")

        async def launch(request):
            assert request.command == "hermes-ci run"
            assert request.get_extra_info("username") == "hermes"
            if scenario == "fixed-timeout-launcher":
                hello = json.loads(await request.stdin.readline())
                assert hello == {"skill_protocol": 2, "timeout_seconds": 2400}
                request.stdout.write((json.dumps({"state": "error", "detail": "Invalid request."}) + "\n").encode())
                request.exit(0)
                return
            # A protocol-2 peer must accept custom prompts and each story session.
            if scenario in ("old-launcher", "newer-launcher"):
                hello = json.loads(await request.stdin.readline())
                assert hello == {"skill_protocol": 2}
                incompatible = 1 if scenario == "old-launcher" else 3
                request.stdout.write((json.dumps({"skill_protocol": incompatible}) + "\n").encode())
                request.exit(0)
                return
            with tempfile.TemporaryDirectory(prefix="fone-ci-", dir="/tmp") as home:
                old_skill = Path(home) / "skills/flipperone-context/references"
                old_skill.mkdir(parents=True)
                (old_skill / "stale.md").write_text("The previously installed skill")
                command = [
                    sys.executable, str(SCRIPT), "agent", "--hermes", str(fake_hermes),
                    "--home", home, "--timeout", "2" if scenario == "timeout" else "15",
                ]
                await RELAY(request, command, tmp_path, os.environ)

        async with asyncssh.listen(
            "127.0.0.1", 0, server_host_keys=[gateway_key],
            authorized_client_keys=asyncssh.import_authorized_keys(bootstrap_key.export_public_key().decode()),
            server_factory=ForwardOnlyFromLoopback, process_factory=launch, encoding=None,
        ) as gateway:
            pinned = asyncssh.generate_private_key("ssh-ed25519") if scenario == "wrong-key" else gateway_key
            env.update({
                "HERMES_CI_HOST": "127.0.0.1",
                "HERMES_CI_PORT": str(gateway.get_port()),
                "HERMES_CI_KNOWN_HOSTS": f"[127.0.0.1]:{gateway.get_port()} {pinned.export_public_key().decode()}",
                "HERMES_CI_SSH_KEY_B64": base64.b64encode(bootstrap_key.export_private_key()).decode(),
            })
            process = await start_job(tmp_path, env, mode="stories" if stories_mode else "prompt",
                                      timeout=None if custom_timeout else 40,
                                      timeout_minutes=40 if custom_timeout else 10)
            if scenario == "cancel":
                async with asyncio.timeout(10):
                    while not fake_hermes.with_suffix(".pid").exists():
                        await asyncio.sleep(0.05)
                process.send_signal(signal.SIGTERM)
            _, stderr = await asyncio.wait_for(process.communicate(), 45)
            assert (tmp_path / "report/result.json").exists(), stderr.decode()
            assert process.returncode == code, (stderr.decode(), (tmp_path / "report/result.json").read_text())
            if scenario in ("timeout", "cancel"):
                pid = int(fake_hermes.with_suffix(".pid").read_text())
                async with asyncio.timeout(10):
                    while True:
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        await asyncio.sleep(0.05)

    asyncio.run(run())
    result = json.loads((tmp_path / "report/result.json").read_text())
    assert result["state"] == state, result
    assert result["place"] == "fone02"
    assert result["timeout_seconds"] == (2400 if custom_timeout else 600)
    if stories_mode:
        assert result["verdict"] == "passed"
        assert [case["id"] for case in result["cases"]] == ["ap", "client"]
        for case in result["cases"]:
            saved = json.loads((tmp_path / "report/cases" / case["id"] / "result.json").read_text())
            assert saved["skill_revision"] == env["GITHUB_SHA"]
            assert saved["story"]["revision"] == env["GITHUB_SHA"]
            assert saved["story"]["source"] == f"docs/agent-tests/{case['id']}.md"
            assert saved["timeout_seconds"] == (2400 if custom_timeout else 600)
            assert saved["report"] == "stdin works. F1 02 diagnostic evidence [redacted]"
            assert (tmp_path / "report/cases" / case["id"] / "tool-results.jsonl").is_file()
    elif state == "completed":
        assert result["verdict"] == ("passed" if custom_timeout else scenario)
        assert result["skill_revision"] == env["GITHUB_SHA"]
        assert len(result["skill_sha256"]) == 64
        assert result["report"] == "stdin works. F1 02 diagnostic evidence [redacted]"
    assert "simulated-dut-password" not in (tmp_path / "report/report.md").read_text()
    if scenario == "wrong-key":
        assert "HostKeyNotVerifiable" in result["detail"]
    elif scenario in ("old-launcher", "newer-launcher"):
        assert "must support checkout skill installation" in result["detail"]
    elif scenario == "fixed-timeout-launcher":
        assert "must support configurable session timeouts" in result["detail"]
        assert not (tmp_path / "report/tool-results.jsonl").exists()
    elif scenario not in ("cancel", "stories", "stories-timeout"):
        assert "F1 02 diagnostic evidence" in (tmp_path / "report/tool-results.jsonl").read_text()


@pytest.mark.parametrize("seconds", [0, -1, 7201, 600.5, True, "2400"])
def test_agent_rejects_invalid_deadlines_before_starting_hermes(tmp_path, seconds):
    process = subprocess.run(
        [sys.executable, str(SCRIPT), "agent", "--home", str(tmp_path), "--hermes", "/missing/hermes"],
        input=json.dumps({"skill_protocol": 2, "timeout_seconds": seconds}) + "\n",
        text=True, capture_output=True, timeout=10,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["state"] == "error"
    assert "Session timeout must be an integer from 1 to 7200 seconds" in result["detail"]


@pytest.mark.parametrize("escape_entry", ["../outside.md", "linked.md"])
def test_skill_install_refuses_unsafe_entries(tmp_path, escape_entry):
    root = CI["SKILL_PATH"]
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        member = tarfile.TarInfo(str(root / escape_entry))
        if escape_entry == "linked.md":
            member.type = tarfile.SYMTYPE
            member.linkname = "/outside"
            tar.addfile(member)
        else:
            body = b"must stay inside the skill"
            member.size = len(body)
            tar.addfile(member, io.BytesIO(body))
    previous = tmp_path / "skills/flipperone-context/SKILL.md"
    previous.parent.mkdir(parents=True)
    previous.write_text("Existing skill")
    data = archive.getvalue()
    with pytest.raises(CI["RunError"], match="invalid entry"):
        CI["install_checkout_skill"](tmp_path, {
            "skill_revision": "a" * 40, "skill_sha256": sha256(data).hexdigest(),
            "archive": base64.b64encode(data).decode(),
        })
    assert previous.read_text() == "Existing skill"
