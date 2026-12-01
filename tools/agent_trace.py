"""Observed execution journals for agent investigations; no model reasoning."""

import argparse
import importlib.util
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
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
SCENARIO_ID = re.compile(r"[a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*")
OUTCOMES = {"passed", "failed", "inconclusive", "interrupted"}
MAX_RECORD_TEXT = 2 * 1024 * 1024
MAX_JOURNAL_TEXT = 32 * 1024 * 1024
MAX_MILESTONE_BYTES = 64 * 1024


def utc(value=None):
    return datetime.fromtimestamp(time.time() if value is None else float(value), timezone.utc).isoformat(timespec="milliseconds")


class Journal:
    def __init__(self, directory, label, secrets=(), live=True, variants=()):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.label, self.secrets, self.live = label, set(secrets), live
        self.records, self.commands = [], {}
        self.text_bytes, self.limited = 0, False
        self.started, self.last_activity = time.monotonic(), time.monotonic()
        self.phase = "starting"
        self.tools = {}
        self.variants = variants
        self.last_idle_notice = 0
        self.last_live_phase = None
        self.noticed_exits = set()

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
        visible_phase = (kind == "phase" and (origin == "agent-announced" or
                         event.get("phase") in {"session_started", "agent_finished", "error", "cancelled"}))
        phase_key = tuple(cleaned.get(key) for key in ("phase", "label", "scenario_id", "attempt", "outcome"))
        if self.live and visible_phase and phase_key != self.last_live_phase:
            self.last_live_phase = phase_key
            visible = {key: cleaned[key] for key in
                       ("timestamp", "type", "origin", "phase", "label", "scenario_id", "attempt", "outcome")
                       if key in cleaned}
            print("[agent-ci] " + json.dumps({"case": self.label, **visible}, ensure_ascii=True), flush=True)
        if self.live and kind in {"tool_result", "tool_record"} and event.get("name") == "terminal":
            from agent_report import tool_exit
            code = tool_exit(event)
            notice = (event.get("tool_call_id"), code)
            if code not in (None, 0) and notice not in self.noticed_exits:
                self.noticed_exits.add(notice)
                print("[agent-ci] " + json.dumps({"case": self.label, "type": "runtime_notice",
                      "tool_call_id": event.get("tool_call_id"), "exit_code": code}), flush=True)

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
        command["pending"] = lines.pop()[-MAX_MILESTONE_BYTES:]
        for line in lines:
            if not line.startswith(MILESTONE_PREFIX.encode()) or len(line) > MAX_MILESTONE_BYTES:
                continue
            try:
                milestone = json.loads(line[len(MILESTONE_PREFIX):])
                if milestone["phase"] not in PHASES or not isinstance(milestone["label"], str):
                    continue
                scope = {}
                if "scenario_id" in milestone:
                    scenario = milestone["scenario_id"]
                    attempt = milestone.get("attempt", 1)
                    if (not isinstance(scenario, str) or not SCENARIO_ID.fullmatch(scenario)
                            or len(scenario) > 120 or type(attempt) is not int or not 1 <= attempt <= 1000):
                        continue
                    scope = {"scenario_id": scenario, "attempt": attempt}
                    for key, limit in (("expected", 800), ("observed", 1200), ("cleanup", 800)):
                        if isinstance(milestone.get(key), str):
                            scope[key] = milestone[key][:limit]
                    if milestone.get("outcome") in OUTCOMES:
                        scope["outcome"] = milestone["outcome"]
                self.record({"type": "phase", "phase": milestone["phase"],
                             "label": milestone["label"][:500], "command_id": identity, **scope}, "agent-announced")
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
        now = time.monotonic()
        if self.live and now - self.last_activity >= 120 and now - self.last_idle_notice >= 120:
            self.last_idle_notice = now
            print("[agent-ci] " + json.dumps({"case": self.label, "type": "heartbeat", "phase": self.phase,
                  "elapsed_seconds": round(now - self.started),
                  "idle_seconds": round(now - self.last_activity)}), flush=True)

    def view(self):
        from agent_report import execution_model
        events = [self.clean(row) for row in self.records]
        tools = {identity: self.clean(row) for identity, row in self.tools.items()}
        return execution_model(self.label, self.clean(self.variants), events, tools)

    def summary(self):
        hydrated = sum(row.get("origin") == "hermes-database" for row in self.tools.values())
        model = self.view()
        return {"path": "trace/index.html", "events": len(self.records), "tool_calls": len(self.tools),
                "commands": len(self.commands), "hydrated_tool_results": hydrated,
                "capture_limited": self.limited,
                "stream_truncated_results": sum(bool(row.get("source_truncated")) for row in self.tools.values()),
                "assessment": "agent-verdict; acceptance criteria are not independently validated",
                "reported_variants": model["reported_variants"], "runtime_issues": len(model["issues"]),
                "announced_variants": model["announced_variants"],
                "nonzero_exit_codes": model["nonzero_exit_codes"],
                "transport_diagnostics": len(model["transport_issues"]),
                "variants": [{"id": row["id"], "attempts": len(row["attempts"]),
                              "agent_outcome": row["attempts"][-1]["agent_outcome"] if row["attempts"] else "not reported",
                              "runtime_issues": len({ref for attempt in row["attempts"] for ref in attempt["issues"]})}
                             for row in model["variants"]]}


    def markdown(self, prefix="trace/"):
        from agent_report import scenario_markdown
        text = scenario_markdown(self.view(), prefix)
        if self.limited:
            text += "\nCapture limits were reached. See capture metadata and affected actions in the HTML journal.\n"
        return text

    def close(self):
        from agent_report import page, scenario_html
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
            sections.append(f"<details id='{name}'><summary>{name} · {escape(str(safe.get('name', 'unknown')))} · "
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
            anchor = row["command_id"] if row["type"] == "command_started" else name
            sections.append(f"<details id='{anchor}'><summary>{escape(name)} · job executor</summary><pre>{escape(body)}</pre></details>")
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
        (self.directory / "journal.html").write_text(document, encoding="utf-8")
        model = self.view()
        (self.directory / "execution.json").write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
        body = scenario_html(model)
        body += "<details><summary>Capture metadata and limits</summary><p>Credentials are redacted. "
        body += f"Capture limit reached: {'yes' if self.limited else 'no'}. Stream previews remaining: {summary['stream_truncated_results']}.</p>"
        for row in cleaned:
            if row.get("capture_truncated"):
                identity = row.get("command_id") or row["id"]
                body += f"<p>{escape(identity)} · {escape(row['type'])} · {escape(json.dumps(row.get('stream_bytes', {})))}</p>"
        body += "<p><a href='summary.json'>Capture summary</a> · <a href='manifest.json'>Redacted file checksums</a></p></details>"
        body += assessments
        (self.directory / "index.html").write_text(page("Execution · " + self.label, body), encoding="utf-8")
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
    parser.add_argument("--scenario", dest="scenario_id")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--expected")
    parser.add_argument("--observed")
    parser.add_argument("--cleanup")
    parser.add_argument("--outcome", choices=sorted(OUTCOMES))
    args = parser.parse_args()
    milestone = {"phase": args.phase, "label": args.label[:500]}
    if args.scenario_id:
        if not SCENARIO_ID.fullmatch(args.scenario_id) or len(args.scenario_id) > 120 or not 1 <= args.attempt <= 1000:
            parser.error("Use a lowercase scenario ID and an attempt number from 1 to 1000.")
        milestone.update(scenario_id=args.scenario_id, attempt=args.attempt)
        for key, limit in (("expected", 800), ("observed", 1200), ("cleanup", 800), ("outcome", 30)):
            if getattr(args, key) is not None:
                milestone[key] = getattr(args, key)[:limit]
    elif any((args.expected, args.observed, args.cleanup, args.outcome)) or args.attempt != 1:
        parser.error("Variant observations and attempt numbers require --scenario.")
    print(MILESTONE_PREFIX + json.dumps(milestone), flush=True)


if __name__ == "__main__":
    main()
