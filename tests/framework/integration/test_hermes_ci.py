"""Exercise the job launcher, reverse SSH path, and report without a device."""

import asyncio
import base64
import json
import os
import signal
from pathlib import Path
import sys
import tempfile
from runpy import run_path
import textwrap

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "tools/hermes_ci.py"
RELAY = run_path(str(SCRIPT))["relay_process"]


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


async def start_job(directory, env, timeout=40):
    return await asyncio.create_subprocess_exec(
        sys.executable, str(SCRIPT), "job", "--out", str(directory / "report"),
        "--run-id", "173/2", "--timeout", str(timeout),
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
    ("cancel", "cancelled", 1), ("wrong-key", "error", 1),
])
def test_reverse_ssh_session_reports_its_outcome(tmp_path, scenario, state, code):
    asyncssh = pytest.importorskip("asyncssh")
    env = prepare_job(tmp_path)
    fake_hermes = tmp_path / "hermes"
    fake_hermes.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""\
        import json
        import os
        from pathlib import Path
        import subprocess
        import sys
        import time

        if sys.argv[1] == "gateway":
            import socket
            sock = socket.socket(socket.AF_UNIX)
            path = str(Path(os.environ["HERMES_HOME"]) / "gateway.sock")
            sock.bind(path)
            sock.listen()
            while True:
                connection, _ = sock.accept()
                connection.close()

        prompt = Path(sys.argv[sys.argv.index("--query-file") + 1]).read_text()
        assert 'Inspect the running version.\\n`false` and $(false) are text.' in prompt
        assert 'flipperone-context' in sys.argv
        overlay = Path(os.environ["HERMES_MANAGED_DIR"]) / "config.yaml"
        terminal = json.loads(overlay.read_text())["terminal"]
        assert terminal["backend"] == "ssh"
        result = subprocess.run(
            ["ssh", "-o", "StrictHostKeyChecking=accept-new",
             "-p", str(terminal["ssh_port"]), "-i", terminal["ssh_key"],
             "job@127.0.0.1",
             'test -r "$FO_LEASE" && test -n "$FO_CONTROL" && '
             'test -z "$HERMES_CI_SSH_KEY_B64$GITHUB_TOKEN" && test "$PWD" = "$GITHUB_WORKSPACE" '
             '&& cat && printf "F1 02 diagnostic evidence"'],
            input="stdin works. ", text=True, capture_output=True, check=True, timeout=10,
        )
        print(json.dumps({{"type": "tool_result", "output": result.stdout}}), flush=True)
        if {scenario!r} in ("timeout", "cancel"):
            Path(__file__).with_suffix(".pid").write_text(str(os.getpid()))
            time.sleep(60)
        answer = json.dumps({{"verdict": {scenario!r}, "report": result.stdout + " simulated-dut-password"}})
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
            with tempfile.TemporaryDirectory(prefix="fone-ci-", dir="/tmp") as home:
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
            process = await start_job(tmp_path, env)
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
    if state == "completed":
        assert result["verdict"] == scenario
        assert result["report"] == "stdin works. F1 02 diagnostic evidence [redacted]"
    assert "simulated-dut-password" not in (tmp_path / "report/report.md").read_text()
    if scenario == "wrong-key":
        assert "HostKeyNotVerifiable" in result["detail"]
    elif scenario != "cancel":
        assert "F1 02 diagnostic evidence" in (tmp_path / "report/tool-results.jsonl").read_text()
