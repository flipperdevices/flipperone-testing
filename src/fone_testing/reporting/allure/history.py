"""Bounded, branch-scoped Allure history transport through Actions artifacts."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

from fone_testing.reporting.evidence.probe import scrub_json

MAX_HISTORY = 16 * 1024 * 1024
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_ROWS = 1000
MAX_CANDIDATES = 20


def decode_json(data):
    def reject(_):
        raise ValueError("Non-finite JSON number")
    return json.loads(data, parse_constant=reject)


def validate_history(data, *, cutoff_ms=None):
    if len(data) > MAX_HISTORY:
        raise ValueError("History exceeds the size limit")
    rows = [decode_json(line) for line in data.splitlines() if line.strip()]
    if len(rows) > MAX_ROWS:
        raise ValueError("History exceeds the launch limit")
    previous = -1
    seen = set()
    for row in rows:
        timestamp = row.get("timestamp") if isinstance(row, dict) else None
        if (not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool)
                or not math.isfinite(timestamp) or timestamp < previous
                or (cutoff_ms is not None and timestamp > cutoff_ms)):
            raise ValueError("History timestamps are not chronological")
        if not isinstance(row.get("uuid"), str) or not row["uuid"] or row["uuid"] in seen:
            raise ValueError("History contains an invalid or duplicate launch")
        metrics = row.get("metrics", {})
        if not isinstance(metrics, dict) or any(
            not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", key)
            or not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            for key, value in metrics.items()
        ):
            raise ValueError("History contains an invalid metric")
        previous = timestamp
        seen.add(row["uuid"])
    return rows


def artifact_name(suite, run_id, attempt):
    return f"allure-history-{suite}-{run_id}-{attempt}"


def read_archive(data, expected, *, cutoff_ms):
    if len(data) > MAX_ARCHIVE:
        raise ValueError("History archive exceeds the size limit")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = {entry.filename: entry for entry in archive.infolist()}
        if len(entries) != len(archive.infolist()) or set(entries) != {"history.jsonl", "history-manifest.json"}:
            raise ValueError("History archive has unexpected entries")
        for name, limit in (("history.jsonl", MAX_HISTORY), ("history-manifest.json", 16384)):
            info = entries[name]
            if info.file_size > limit or stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError("History archive entry is invalid")
        history = archive.read("history.jsonl")
        manifest = decode_json(archive.read("history-manifest.json"))
    if any(manifest.get(key) != value for key, value in expected.items()):
        raise ValueError("History provenance does not match the selected workflow")
    if manifest.get("sha256") != hashlib.sha256(history).hexdigest():
        raise ValueError("History checksum does not match")
    validate_history(history, cutoff_ms=cutoff_ms)
    return history


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme != "https":
            raise ValueError("Artifact redirect must use HTTPS")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            redirected.remove_header("Authorization")
        return redirected


class GitHub:
    def __init__(self, repository, token):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid repository identity")
        self.base = f"https://api.github.com/repos/{repository}/"
        self.token = token
        self.deadline = time.monotonic() + 180
        self.opener = build_opener(SafeRedirect())

    def get(self, path, *, archive=False):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("History lookup exceeded its deadline")
        request = Request(self.base + path, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "flipperone-system-tests-history/1",
        })
        limit = MAX_ARCHIVE if archive else 2 * 1024 * 1024
        with self.opener.open(request, timeout=min(15, remaining)) as response:
            chunks, total = [], 0
            read = getattr(response, "read1", response.read)
            while total <= limit:
                if time.monotonic() >= self.deadline:
                    raise ValueError("History lookup exceeded its deadline")
                chunk = read(min(65536, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > limit:
                raise ValueError("History response exceeds its size limit")
        data = b"".join(chunks)
        return data if archive else decode_json(data)


def epoch_ms(value):
    from datetime import datetime
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def restore(client, suite, run_id, attempt, output):
    current = client.get(f"actions/runs/{run_id}")
    branch = current.get("head_branch")
    workflow_id = current.get("workflow_id")
    repository = current.get("head_repository", {}).get("full_name")
    if not branch or not isinstance(workflow_id, int) or not repository:
        raise ValueError("Current run has incomplete provenance")
    cutoff = epoch_ms(current["created_at"])
    context = {"schema": 1, "suite": suite, "workflow_id": workflow_id,
               "branch": branch, "repository": repository,
               "run_id": str(run_id), "run_attempt": str(attempt)}
    output.mkdir(parents=True, exist_ok=True)
    # Keep enough identity to seal a newly generated history even if retrieval fails.
    (output / "selection.json").write_text(json.dumps({"current": context, "status": "searching"}, indent=2) + "\n")
    query = urlencode({"branch": branch, "status": "completed", "per_page": 100})
    runs = client.get(f"actions/workflows/{workflow_id}/runs?{query}")["workflow_runs"]
    candidates = [run for run in runs if str(run.get("id")) != str(run_id)
                  and run.get("workflow_id") == workflow_id and run.get("head_branch") == branch
                  and run.get("head_repository", {}).get("full_name") == repository
                  and epoch_ms(run["created_at"]) < cutoff and epoch_ms(run["updated_at"]) <= cutoff]
    candidates.sort(key=lambda run: (run["created_at"], run["run_attempt"]), reverse=True)
    history, selected, rejected = b"", None, []
    for run in candidates[:MAX_CANDIDATES]:
        artifacts = client.get(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        name = artifact_name(suite, run["id"], run["run_attempt"])
        matching = [artifact for artifact in artifacts if artifact.get("name") == name and not artifact.get("expired")]
        for artifact in matching:
            if artifact.get("size_in_bytes", MAX_ARCHIVE + 1) > MAX_ARCHIVE:
                rejected.append({"run_id": run["id"], "reason": "archive-size"})
                continue
            expected = {**context, "run_id": str(run["id"]), "run_attempt": str(run["run_attempt"])}
            try:
                data = client.get(f"actions/artifacts/{artifact['id']}/zip", archive=True)
                history = read_archive(data, expected, cutoff_ms=cutoff)
            except (ValueError, KeyError, zipfile.BadZipFile):
                rejected.append({"run_id": run["id"], "reason": "invalid-history"})
                continue
            selected = {"run_id": str(run["id"]), "artifact_id": artifact["id"], "sha256": hashlib.sha256(history).hexdigest()}
            break
        if selected:
            break
    # Prior files are already sanitized by finish; redact again at this boundary.
    secrets = [client.token] if getattr(client, "token", None) else []
    # Leave room for the current launch while retaining a bounded rolling history.
    rows = [scrub_json(row, secrets) for row in validate_history(history, cutoff_ms=cutoff)[-(MAX_ROWS - 1):]]
    (output / "history.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = {"current": context, "status": "restored" if selected else "empty", "selected": selected, "rejected": rejected}
    (output / "selection.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def seal(history, context_path):
    context = decode_json(context_path.read_bytes())["current"]
    data = history.read_bytes()
    rows = validate_history(data)
    if not rows:
        raise ValueError("Cannot publish empty Allure history")
    sanitized = "".join(json.dumps(scrub_json(row)) + "\n" for row in rows).encode()
    history.write_bytes(sanitized)
    manifest = {**context, "sha256": hashlib.sha256(sanitized).hexdigest(), "launches": len(rows)}
    history.with_name("history-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    load = subparsers.add_parser("restore")
    load.add_argument("--suite", required=True)
    load.add_argument("--output", type=Path, required=True)
    save = subparsers.add_parser("seal")
    save.add_argument("--history", type=Path, required=True)
    save.add_argument("--context", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "restore":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", args.suite):
                raise ValueError("Invalid suite name")
            run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
            if not run_id.isdecimal() or not attempt.isdecimal():
                raise ValueError("Invalid run identity")
            client = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
            result = restore(client, args.suite, run_id, attempt, args.output)
            print(json.dumps({"status": result["status"], "selected": result["selected"], "rejected": len(result["rejected"])}))
        else:
            result = seal(args.history, args.context)
            print(json.dumps({"history_sealed": True, "launches": result["launches"]}))
        return 0
    except Exception as error:
        # HTTP messages may contain signed artifact URLs; never echo exception text.
        detail = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
        print(f"Allure history operation failed ({detail})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
