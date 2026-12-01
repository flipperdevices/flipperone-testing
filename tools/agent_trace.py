"""Observed execution journals for agent investigations; no model reasoning."""

import argparse
import importlib.util
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import time

_spec = importlib.util.spec_from_file_location(
    "_agent_evidence_redaction", Path(__file__).resolve().parents[1] / "src/fone_testing/reporting/evidence/redaction.py")
_redaction = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_redaction)
clean_text = _redaction.clean_text
is_sensitive_key = _redaction.is_sensitive_key
sensitive_values = _redaction.sensitive_values
environment_secrets = _redaction.environment_secrets


MILESTONE_PREFIX = "FONE_AGENT_MILESTONE "
PHASES = {"preflight", "setup", "execute", "cleanup", "report"}
MAX_RECORD_TEXT = 2 * 1024 * 1024
MAX_JOURNAL_TEXT = 32 * 1024 * 1024


def utc(value=None):
    return datetime.fromtimestamp(time.time() if value is None else float(value), timezone.utc).isoformat(timespec="milliseconds")


class Journal:
    def __init__(self, directory, label, secrets=(), live=True):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.label, self.secrets, self.live = label, set(secrets), live
        self.records, self.commands = [], {}
        self.text_bytes, self.limited = 0, False
        self.started, self.last_activity = time.monotonic(), time.monotonic()
        self.phase = "starting"
        self.tools = {}

    def clean(self, value):
        self.secrets.update(sensitive_values(value))
        if isinstance(value, dict):
            return {key: "[redacted]" if is_sensitive_key(key) else self.clean(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [self.clean(item) for item in value]
        if isinstance(value, str):
            try:
                nested = json.loads(value)
            except (ValueError, TypeError):
                return clean_text(value, self.secrets)
            if isinstance(nested, (dict, list)):
                return json.dumps(self.clean(nested), ensure_ascii=False, indent=2)
            return clean_text(value, self.secrets)
        return value

    def record(self, event, origin="hermes"):
        event = dict(event)
        self.limited = self.limited or bool(event.get("capture_truncated"))
        for key in ("input", "output", "stdin", "stdout", "stderr", "command"):
            if key not in event:
                continue
            text = event[key] if isinstance(event[key], str) else json.dumps(event[key])
            size = len(text.encode())
            available = min(MAX_RECORD_TEXT, max(0, MAX_JOURNAL_TEXT - self.text_bytes))
            if size > available:
                event[key] = text.encode()[:available].decode(errors="replace") + "\n[capture limit reached]"
                event["capture_truncated"] = True
                self.limited = True
            self.text_bytes += min(size, available)
        event = {"id": f"E{len(self.records) + 1:05d}", "timestamp": utc(),
                 "origin": origin, **event}
        self.records.append(event)
        self.last_activity = time.monotonic()
        kind = event.get("type")
        if kind == "phase":
            self.phase = event.get("phase", self.phase)
        if kind in {"tool_use", "tool_result", "tool_record"}:
            if kind in {"tool_result", "tool_record"}:
                try:
                    output = json.loads(event.get("output") or "")
                    if isinstance(output, dict):
                        event["is_error"] = bool(event.get("is_error") or output.get("error")
                                                 or output.get("exit_code", 0))
                except (ValueError, TypeError):
                    pass
            identity = event.get("tool_call_id") or f"unmatched-{event['id']}"
            action = self.tools.setdefault(identity, {"id": identity, "timestamp": event["timestamp"]})
            action.update({key: value for key, value in event.items()
                           if key not in {"id", "timestamp"} or key == "timestamp" and kind != "tool_result"})
            action["id"] = identity
            if kind in {"tool_result", "tool_record"}:
                action["completed"] = True
        cleaned = self.clean(event)
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(cleaned, ensure_ascii=False) + "\n")
        if self.live and kind in {"phase", "tool_use", "tool_result", "command_started", "command_finished"}:
            visible = {key: cleaned[key] for key in
                       ("timestamp", "type", "origin", "phase", "label", "name", "tool_call_id",
                        "command_id", "exit_code", "duration_ms", "is_error") if key in cleaned}
            inputs = cleaned.get("input") or {}
            if isinstance(inputs, dict):
                action = next((str(inputs[key]) for key in ("command", "path", "file_path", "pattern") if key in inputs), "")
            else:
                action = str(inputs)
            action = cleaned.get("command") or action
            if action:
                visible["action"] = action.splitlines()[0][:180]
            print("[agent-ci] " + json.dumps({"case": self.label, **visible}, ensure_ascii=True), flush=True)

    def command_started(self, command):
        identity = f"C{len(self.commands) + 1:04d}"
        self.commands[identity] = {"command": command, "started": time.monotonic(),
                                   "streams": {}, "sizes": Counter(), "pending": b""}
        self.record({"type": "command_started", "command_id": identity, "command": command}, "job-executor")
        return identity

    def command_data(self, identity, stream, chunk):
        command = self.commands[identity]
        command["sizes"][stream] += len(chunk)
        buffer = command["streams"].setdefault(stream, bytearray())
        buffer.extend(chunk[:max(0, MAX_RECORD_TEXT - len(buffer))])
        if stream != "stdout":
            return
        pending = command["pending"] + chunk
        lines = pending.split(b"\n")
        command["pending"] = lines.pop()[-8192:]
        for line in lines:
            if not line.startswith(MILESTONE_PREFIX.encode()) or len(line) > 8192:
                continue
            try:
                milestone = json.loads(line[len(MILESTONE_PREFIX):])
                if milestone["phase"] not in PHASES or not isinstance(milestone["label"], str):
                    continue
                self.record({"type": "phase", "phase": milestone["phase"],
                             "label": milestone["label"][:500], "command_id": identity}, "agent-announced")
            except (ValueError, KeyError, TypeError):
                continue

    def command_finished(self, identity, exit_code, cancelled=False):
        command = self.commands[identity]
        truncated = any(command["sizes"][name] > len(data) for name, data in command["streams"].items())
        self.limited = self.limited or truncated
        self.record({"type": "command_finished", "command_id": identity, "exit_code": exit_code,
                     "cancelled": cancelled, "duration_ms": round((time.monotonic() - command["started"]) * 1000),
                     "stream_bytes": dict(command["sizes"]), "capture_truncated": truncated,
                     **{name: bytes(data).decode(errors="replace") for name, data in command["streams"].items()}},
                    "job-executor")
        command["streams"].clear()

    def heartbeat(self):
        if self.live:
            print("[agent-ci] " + json.dumps({"case": self.label, "type": "heartbeat", "phase": self.phase,
                  "elapsed_seconds": round(time.monotonic() - self.started),
                  "idle_seconds": round(time.monotonic() - self.last_activity)}), flush=True)

    def summary(self):
        hydrated = sum(row.get("origin") == "hermes-database" for row in self.tools.values())
        return {"path": "trace/index.html", "events": len(self.records), "tool_calls": len(self.tools),
                "commands": len(self.commands), "hydrated_tool_results": hydrated,
                "capture_limited": self.limited,
                "stream_truncated_results": sum(bool(row.get("source_truncated")) for row in self.tools.values()),
                "assessment": "agent-verdict; acceptance criteria are not independently validated"}

    def markdown(self, prefix="trace/"):
        rows = [f"### Recorded execution — {self.label}",
                "The verdict is the agent's assessment. This journal records actions and returned data; "
                "it does not independently validate acceptance criteria.",
                f"Full journal in the downloaded artifact: <code>{prefix}index.html</code> and <code>{prefix}events.jsonl</code>.",
                f"Tools: {len(self.tools)}; SSH commands: {len(self.commands)}; "
                f"stored results recovered: {self.summary()['hydrated_tool_results']}; "
                f"stream previews remaining: {self.summary()['stream_truncated_results']}. "
                "Agent-announced milestones describe intent, not verified completion."]
        if self.limited:
            rows.append("**Capture limits were reached. Some payloads are incomplete; the verdict has not been independently checked.**")
        rows.extend(("| Time (UTC) | Milestone | Source |", "| --- | --- | --- |"))
        for record in self.records:
            if record.get("type") == "phase":
                label = self.clean(str(record.get("label") or record.get("phase", ""))).replace("|", "&#124;").replace("\n", " ")
                rows.append(f"| {record['timestamp']} | {label} | {record['origin']} |")
        rows.extend(("\n<details><summary>Recorded tool calls and commands</summary>\n",
                     "| ID | UTC | Tool / command | Duration (ms) | Outcome |", "| --- | --- | --- | --- | --- |"))
        for index, action in enumerate(self.tools.values(), 1):
            inputs = self.clean(action.get("input") or {})
            text = inputs if isinstance(inputs, str) else json.dumps(inputs, ensure_ascii=False)
            preview = escape(text[:180]).replace("|", "&#124;").replace("\n", " ")
            outcome = "error" if action.get("is_error") else "returned" if action.get("completed") else "unfinished"
            rows.append(f"| T{index:04d} | {action['timestamp']} | {escape(str(action.get('name', 'unknown')))}: {preview} "
                        f"| {action.get('duration_ms', 'unavailable')} | {outcome} |")
        for record in self.records:
            if record.get("type") == "command_started":
                preview = escape(self.clean(record["command"])[:180]).replace("|", "&#124;").replace("\n", " ")
                finish = next((row for row in self.records if row.get("type") == "command_finished"
                               and row.get("command_id") == record["command_id"]), {})
                rows.append(f"| {record['command_id']} | {record['timestamp']} | {preview} "
                            f"| {finish.get('duration_ms', 'unavailable')} | exit {finish.get('exit_code', 'unfinished')} |")
        rows.append("</details>")
        return "\n\n".join(rows[:4]) + "\n\n" + "\n".join(rows[4:]) + "\n"

    def close(self):
        cleaned = [self.clean(row) for row in self.records]
        (self.directory / "events.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cleaned), encoding="utf-8")
        (self.directory / "summary.json").write_text(json.dumps(self.summary(), indent=2), encoding="utf-8")
        (self.directory / "tool-results.jsonl").write_text(
            "".join(json.dumps(self.clean(row), ensure_ascii=False) + "\n" for row in self.tools.values()), encoding="utf-8")
        actions = self.directory / "actions"
        actions.mkdir(exist_ok=True)
        sections = []
        for index, action in enumerate(self.tools.values(), 1):
            safe = self.clean(action)
            name = f"T{index:04d}"
            body = json.dumps(safe, ensure_ascii=False, indent=2)
            (actions / f"{name}.json").write_text(body, encoding="utf-8")
            inputs = safe.get("input") or {}
            input_values = inputs if isinstance(inputs, dict) else {"value": inputs}
            preview = next((str(input_values[key]) for key in ("command", "path", "file_path", "pattern")
                            if key in input_values), "")
            details = "".join(f"<h4>Input: {escape(str(key))}</h4><pre>"
                              f"{escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))}</pre>"
                              for key, value in input_values.items())
            output = safe.get("output") or ""
            details += f"<h4>Returned data</h4><pre>{escape(str(output))}</pre>"
            try:
                returned = json.loads(output)
                if isinstance(returned, dict):
                    for key in ("output", "content", "stdout", "stderr"):
                        if isinstance(returned.get(key), str):
                            details += f"<h4>Returned text: {key}</h4><pre>{escape(returned[key])}</pre>"
            except (ValueError, TypeError):
                pass
            metadata = {key: value for key, value in safe.items() if key not in {"input", "output"}}
            sections.append(f"<details><summary>{name} · {escape(str(safe.get('name', 'unknown')))} · "
                            f"{escape(preview[:120].replace(chr(10), ' '))} · "
                            f"{'error' if safe.get('is_error') else 'returned' if safe.get('completed') else 'unfinished'}"
                            f"</summary><pre>{escape(json.dumps(metadata, indent=2))}</pre>{details}</details>")
        for row in cleaned:
            if row.get("type") not in {"command_started", "command_finished"}:
                continue
            name = row["command_id"] + ("-start" if row["type"] == "command_started" else "-result")
            body = json.dumps(row, ensure_ascii=False, indent=2)
            (actions / f"{name}.json").write_text(body, encoding="utf-8")
            for key, suffix in (("command", "command.sh"), ("stdin", "stdin.txt"),
                                ("stdout", "stdout.txt"), ("stderr", "stderr.txt")):
                if key in row:
                    (actions / f"{row['command_id']}.{suffix}").write_text(row[key], encoding="utf-8")
            sections.append(f"<details><summary>{escape(name)} · job executor</summary><pre>{escape(body)}</pre></details>")
        milestones = "".join("<tr><td>" + escape(row["timestamp"]) + "</td><td>" +
                             escape(str(row.get("label") or row.get("phase", ""))) + "</td><td>" +
                             escape(row["origin"]) + "</td></tr>" for row in cleaned if row.get("type") == "phase")
        title = escape(self.label)
        assessments = "".join(f"<details><summary>Agent interpretation · {escape(str(row.get('verdict')))} "
                              f"(not independently verified)</summary><pre>{escape(str(row.get('report', '')))}</pre></details>"
                              for row in cleaned if row.get("type") == "agent_assessment")
        summary = self.summary()
        document = (f"<!doctype html><html lang='en'><meta charset='utf-8'><title>Execution journal · {title}</title>"
                    "<style>body{font:16px system-ui;max-width:1200px;margin:32px auto;padding:0 20px}"
                    "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:16px}"
                    "details{border:1px solid #ccc;padding:12px;margin:10px 0}summary{cursor:pointer}"
                    "td,th{text-align:left;padding:8px;border-bottom:1px solid #ddd}</style>"
                    f"<h1>Execution journal · {title}</h1>"
                    "<p><strong>The verdict is an agent assessment, not an independently verified result.</strong></p>"
                    "<p>launcher/job-executor records describe observed execution. Agent-announced milestones "
                    "describe intent. Tool responses are as returned or stored by Hermes; native tool truncation may apply. "
                    "stdin/stdout/stderr are captured separately for SSH commands. Credentials are redacted.</p>"
                    f"<p><strong>{summary['tool_calls']} tool calls</strong> · "
                    f"<strong>{summary['commands']} SSH commands</strong> · "
                    f"{summary['hydrated_tool_results']} stored responses recovered</p>"
                    f"<p>Capture limit reached: {'yes' if self.limited else 'no'}. "
                    f"Stream previews remaining: {summary['stream_truncated_results']}.</p>"
                    "<p><a href='events.jsonl'>All events</a> · <a href='tool-results.jsonl'>Tool records</a> · "
                    "<a href='summary.json'>Capture metadata</a></p>"
                    "<h2>Milestones</h2><table><tr><th>UTC</th><th>Milestone</th><th>Source</th></tr>"
                    + milestones + "</table>" + assessments +
                    "<h2>Tools and SSH commands</h2>" + "".join(sections) + "</html>")
        (self.directory / "index.html").write_text(document, encoding="utf-8")
        (self.directory / "index.md").write_text(self.markdown(), encoding="utf-8")
        manifest = {str(path.relative_to(self.directory)): sha256(path.read_bytes()).hexdigest()
                    for path in self.directory.rglob("*") if path.is_file() and path.name != "manifest.json"}
        (self.directory / "manifest.json").write_text(json.dumps(
            {"content": "redacted artifact bytes; not an authenticity signature", "sha256": manifest}, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["milestone"])
    parser.add_argument("phase", choices=sorted(PHASES))
    parser.add_argument("label")
    args = parser.parse_args()
    print(MILESTONE_PREFIX + json.dumps({"phase": args.phase, "label": args.label[:500]}), flush=True)


if __name__ == "__main__":
    main()
