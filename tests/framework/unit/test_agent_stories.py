"""Committed story selection, suite outcomes and cancellation without hardware."""

import asyncio
from hashlib import sha256
import importlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def selection(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / "tools"))
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    return importlib.import_module("agent_tests")


@pytest.fixture
def checkout(tmp_path):
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    stories = tmp_path / "docs/agent-tests/wifi"
    stories.mkdir(parents=True)
    for name in ("client", "access-point"):
        (stories / (name + ".md")).write_text("# " + name, encoding="utf-8")
    (tmp_path / "docs/agent-tests/README.md").write_text("Not a test", encoding="utf-8")
    subprocess.run([*git, "add", "docs/agent-tests"], check=True)
    subprocess.run([*git, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "Stories"], check=True)
    return tmp_path


def test_selects_committed_stories_with_stable_identity(selection, checkout):
    (checkout / "docs/agent-tests/wifi/client.md").write_text("Uncommitted instructions")
    (checkout / "docs/agent-tests/untracked.md").write_text("Untracked instructions")
    cases = selection.select_stories(checkout)
    assert [case["id"] for case in cases] == ["wifi/access-point", "wifi/client"]
    client = cases[1]
    assert client["sha256"] == sha256(b"# client").hexdigest()
    assert client["source"] == "docs/agent-tests/wifi/client.md"
    assert len(client["revision"]) == 40
    assert client["prompt"].endswith("# client")
    assert "Uncommitted" not in client["prompt"]


def test_explicit_selection_preserves_order(selection, checkout):
    cases = selection.select_stories(checkout, "wifi/client.md,\n wifi/access-point")
    assert [case["id"] for case in cases] == ["wifi/client", "wifi/access-point"]


def test_repository_catalog_fits_the_transport_budget(selection, checkout):
    source = Path(__file__).parents[3] / "docs/agent-tests"
    for path in source.rglob("*.md"):
        target = checkout / "docs/agent-tests" / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "add", "docs/agent-tests"], check=True)
    subprocess.run([*git, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "Repository catalog"], check=True)
    stories = selection.select_stories(checkout)
    assert len(stories) >= 3
    for story in stories:
        assert "## Acceptance criteria" in story["prompt"]
        assert "## Cleanup" in story["prompt"]


def test_story_symlinks_are_rejected(selection, checkout):
    git = ["git", "-C", str(checkout)]
    blob = subprocess.check_output([*git, "hash-object", "-w", "--stdin"], input=b"/outside/story.md\n").decode().strip()
    subprocess.run([*git, "update-index", "--add", "--cacheinfo", f"120000,{blob},docs/agent-tests/linked.md"], check=True)
    subprocess.run([*git, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "Linked story"], check=True)
    with pytest.raises(selection.SelectionError, match="regular committed file"):
        selection.select_stories(checkout)


@pytest.mark.parametrize("names", ["", "../README", "wifi/missing", "wifi/client,wifi/client", "all,wifi/client"])
def test_invalid_selection_fails_before_running_any_story(selection, checkout, names):
    with pytest.raises(selection.SelectionError):
        selection.select_stories(checkout, names)


def test_modes_and_revisions_cannot_be_mixed(selection, checkout, monkeypatch):
    with pytest.raises(selection.SelectionError, match="custom prompt"):
        selection.select_stories(checkout, raw_prompt=json.dumps("Custom task"))
    monkeypatch.setenv("GITHUB_SHA", "0" * 40)
    with pytest.raises(selection.SelectionError, match="revision"):
        selection.select_stories(checkout)


@pytest.mark.parametrize("body", ["", "x" * 8_000])
def test_empty_or_oversized_story_is_rejected(selection, checkout, body):
    (checkout / "docs/agent-tests/wifi/client.md").write_text(body)
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "add", "docs/agent-tests"], check=True)
    subprocess.run([*git, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                    "-c", "commit.gpgSign=false", "commit", "-qm", "Invalid story"], check=True)
    with pytest.raises(selection.SelectionError, match="empty or exceeds"):
        selection.select_stories(checkout)


@pytest.mark.parametrize("raw", ['""', '"   "', "null", "[]", json.dumps("x" * 8_001)])
def test_prompt_mode_needs_a_nonempty_bounded_string(selection, raw):
    with pytest.raises(selection.SelectionError):
        selection.custom_prompt(raw)


def test_prompt_remains_literal_data(selection):
    prompt = "Проверь Wi-Fi\n$(false) and `false`"
    assert selection.custom_prompt(json.dumps(prompt)) == prompt


@pytest.mark.parametrize("minutes, seconds", [(1, 60), (10, 600), (40, 2400), (120, 7200)])
def test_session_deadline_is_expressed_in_minutes(selection, minutes, seconds):
    assert selection.session_timeout_seconds(minutes) == seconds


@pytest.mark.parametrize("minutes", [0, -1, 121, 1.5, "10", True])
def test_session_deadline_rejects_invalid_values(selection, minutes):
    with pytest.raises(selection.SelectionError, match="whole number from 1 to 120 minutes"):
        selection.session_timeout_seconds(minutes)


@pytest.fixture
def launcher(selection):
    if sys.platform != "linux":
        pytest.skip("The Hermes launcher requires Linux process and SSH APIs")
    pytest.importorskip("asyncssh")
    return importlib.import_module("hermes_ci")


@pytest.mark.parametrize("reason, limited", [("max_iterations", True), ("runtime_failure", False)])
def test_agent_failure_keeps_partial_report_and_identifies_iteration_limit(launcher, reason, limited):
    async def events():
        yield json.dumps({"type": "result", "exit_code": 1, "error": reason,
                          "text": "Checks remain unverified; cleanup was not confirmed."})

    async def wait():
        return 1

    process = SimpleNamespace(stdout=events(), wait=wait)
    result = asyncio.run(launcher.collect_agent_result(process, []))
    assert result["state"] == "error"
    assert "cleanup was not confirmed" in result["report"]
    assert (result.get("agent_error_kind") == "iteration_limit") is limited
    assert ("iteration budget" in result["detail"]) is limited


@pytest.mark.parametrize("first, expected", [
    ({"state": "completed", "verdict": "passed"}, "passed"),
    ({"state": "completed", "verdict": "failed"}, "failed"),
    ({"state": "completed", "verdict": "inconclusive"}, "inconclusive"),
    ({"state": "timeout", "detail": "Timed out"}, "inconclusive"),
])
def test_each_story_has_a_report_and_failures_do_not_suppress_later_cases(launcher, tmp_path, monkeypatch, first, expected):
    stories = [{"id": name, "source": "docs/agent-tests/" + name + ".md", "revision": "a" * 40,
                "sha256": "b" * 64, "prompt": name} for name in ("wifi/client", "wifi/access-point")]
    calls = []

    async def run(args, prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return {**first, "report": "observed DUT password"}
        # A partial report must never mark an unfinished selection as passed.
        partial = json.loads((args.out / "result.json").read_text())
        assert partial["verdict"] != "passed"
        assert partial["cases"][1]["state"] == "running"
        return {"state": "completed", "verdict": "passed", "report": "AP verified"}

    monkeypatch.setattr(launcher, "run_job", run)
    args = SimpleNamespace(out=tmp_path, run_id="123/1")
    lease = {"lease": "test", "duts": [{"network": {"password": "DUT password"}}]}
    result = asyncio.run(launcher.run_story_suite(args, stories, lease))
    assert calls == ["wifi/client", "wifi/access-point"]
    assert result["verdict"] == expected
    for story in stories:
        assert (tmp_path / "cases" / story["id"] / "result.json").is_file()
    assert "DUT password" not in (tmp_path / "report.md").read_text()
    assert "| Story | Execution | Agent assessment | Variant outcomes reported | Runtime remarks |" in result["report"]


def test_cancellation_records_remaining_stories_without_starting_them(launcher, tmp_path, monkeypatch, capsys):
    calls = []

    async def run(args, prompt):
        calls.append(prompt)
        raise asyncio.CancelledError

    monkeypatch.setattr(launcher, "run_job", run)
    stories = [{"id": name, "source": name + ".md", "revision": "a" * 40,
                "sha256": "b" * 64, "prompt": name} for name in ("client", "ap")]
    args = SimpleNamespace(out=tmp_path, run_id="123/1")
    result = asyncio.run(launcher.run_story_suite(args, stories, None))
    assert calls == ["client"]
    assert result["state"] == "cancelled"
    assert result["verdict"] == "inconclusive"
    assert [case["state"] for case in result["cases"]] == ["cancelled", "cancelled"]
    progress = capsys.readouterr().out
    assert "Story ap: starting" not in progress
    assert "Story ap: not started (cancelled)" in progress
