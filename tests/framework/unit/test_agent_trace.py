"""Execution capture and disclosure must not depend on the agent's verdict."""

import importlib
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


@pytest.fixture
def trace(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / "tools"))
    return importlib.import_module("agent_trace")


def test_all_calls_and_large_outputs_remain_available_and_escaped(trace, tmp_path):
    journal = trace.Journal(tmp_path, "wifi/client", secrets={"dut-private-value"}, live=False)
    output = "x" * 14000 + "<script>alert(1)</script> dut-private-value"
    for index in range(24):
        journal.record({"type": "tool_use", "name": "terminal", "tool_call_id": str(index),
                        "input": {"command": "run a real check"}})
        journal.record({"type": "tool_result", "name": "terminal", "tool_call_id": str(index), "output": output})
    journal.close()
    assert journal.summary()["tool_calls"] == 24
    records = [json.loads(line) for line in (tmp_path / "tool-results.jsonl").read_text().splitlines()]
    assert len(records) == 24
    assert records[-1]["output"].startswith("x" * 14000)
    page = (tmp_path / "journal.html").read_text()
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "dut-private-value" not in page
    assert "not an independently verified result" in page
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    for name, digest in manifest["sha256"].items():
        assert sha256((tmp_path / name).read_bytes()).hexdigest() == digest


def test_executor_records_input_streams_and_announced_milestones_live(trace, tmp_path, capsys):
    journal = trace.Journal(tmp_path, "wifi/access-point")
    identity = journal.command_started("python3 -")
    journal.command_data(identity, "stdin", b"print('actual script')\n")
    marker = (trace.MILESTONE_PREFIX + json.dumps({"phase": "execute", "label": "5 GHz payload"}) + "\n").encode()
    journal.command_data(identity, "stdout", marker[:15])
    journal.command_data(identity, "stdout", marker[15:])
    journal.command_data(identity, "stdout", b'{"bytes":262144,"password":"temporary-ap-value"}\n')
    journal.command_data(identity, "stderr", b"diagnostic stderr\n")
    journal.command_finished(identity, 7)
    live = capsys.readouterr().out
    assert "agent-announced" in live
    assert "5 GHz payload" in live
    assert "temporary-ap-value" not in live
    journal.close()
    assert "actual script" in (tmp_path / "actions/C0001.stdin.txt").read_text()
    assert "temporary-ap-value" not in (tmp_path / "actions/C0001.stdout.txt").read_text()
    result = json.loads((tmp_path / "actions/C0001-result.json").read_text())
    assert result["exit_code"] == 7
    assert result["stream_bytes"]["stderr"] == len(b"diagnostic stderr\n")


def test_limits_are_visible_without_dropping_action_identities(trace, tmp_path, monkeypatch):
    monkeypatch.setattr(trace, "MAX_RECORD_TEXT", 64)
    monkeypatch.setattr(trace, "MAX_JOURNAL_TEXT", 128)
    journal = trace.Journal(tmp_path, "bounded capture", live=False)
    for index in range(20):
        journal.record({"type": "tool_result", "tool_call_id": str(index), "output": "z" * 200})
    journal.close()
    assert journal.summary()["tool_calls"] == 20
    assert journal.summary()["capture_limited"]
    assert "Capture limits were reached" in journal.markdown()


def test_milestone_cli_works_without_an_installed_project(trace):
    process = subprocess.run(
        [sys.executable, "-I", trace.__file__, "milestone", "preflight", "DUT and equipment"],
        text=True, capture_output=True, timeout=10,
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout.removeprefix(trace.MILESTONE_PREFIX)) == {
        "phase": "preflight", "label": "DUT and equipment"}


@pytest.mark.parametrize("enabled", [False, True])
def test_legacy_sessions_do_not_require_the_new_milestone_helper(trace, tmp_path, enabled):
    if sys.platform != "linux":
        pytest.skip("Launcher uses Linux process APIs")
    launcher = importlib.import_module("hermes_ci")
    request = {"port": 2222, "host_key": "ssh-ed25519 test-key", "client_key": "test-key",
               "cwd": "/workspace", "prompt": "Check the running device", "session": "a" * 32}
    query, _ = launcher.prepare_agent_run(tmp_path, request, tmp_path / "home", stream_trace=enabled)
    assert ("tools/agent_trace.py milestone" in query.read_text()) is enabled


def test_full_database_results_hydrate_streamed_previews_without_reading_reasoning(trace, tmp_path):
    if sys.platform != "linux":
        pytest.skip("Launcher uses Linux process APIs")
    launcher = importlib.import_module("hermes_ci")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, tool_calls TEXT,"
                   "tool_call_id TEXT, tool_name TEXT, content TEXT, timestamp REAL)")
        calls = json.dumps([{"id": "call-1", "function": {"name": "terminal", "arguments": '{"command":"check AP"}'}}])
        db.execute("INSERT INTO messages VALUES (1,'session-1','assistant',?,NULL,NULL,?,1)",
                   (calls, "PRIVATE_REASONING_NOT_FOR_JOURNAL"))
        db.execute("INSERT INTO messages VALUES (2,'session-1','tool',NULL,'call-1','terminal',?,2)", ("x" * 16000,))
    events = launcher.load_tool_history(tmp_path, "session-1")
    journal = trace.Journal(tmp_path / "trace", "wifi/access-point", live=False)
    journal.record({"type": "tool_result", "name": "terminal", "tool_call_id": "call-1",
                    "output": "x" * 5000 + "...", "source_truncated": True})
    for event in events:
        journal.record(event, "hermes-database")
    journal.close()
    assert journal.summary()["tool_calls"] == 1
    assert journal.summary()["hydrated_tool_results"] == 1
    assert journal.summary()["stream_truncated_results"] == 0
    action = json.loads((tmp_path / "trace/actions/T0001.json").read_text())
    assert action["input"]["command"] == "check AP"
    assert len(action["output"]) == 16000
    assert "PRIVATE_REASONING_NOT_FOR_JOURNAL" not in (tmp_path / "trace/events.jsonl").read_text()
