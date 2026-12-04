"""Scenario and attempt views over the captured journal; no product verdict engine."""

from datetime import datetime
from html import escape
import json


STYLE = """
body{font:15px/1.5 system-ui,sans-serif;color:#17233a;background:#f5f7fb;margin:0}
main{max-width:1120px;margin:36px auto;padding:0 24px}h1{font-size:28px;margin-bottom:8px}
h2{font-size:20px;margin-top:28px}h3{font-size:17px}a{color:#2357b3}
.muted{color:#58677f}.panel,details{background:white;border:1px solid #dce3ee;border-radius:10px;padding:18px;margin:12px 0}
summary{cursor:pointer;font-weight:600}.badge{display:inline-block;background:#edf2fa;border-radius:5px;padding:2px 9px;margin:0 4px;font-size:13px}
.attention{background:#fff3db;color:#784b00}.metrics{display:flex;gap:12px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:10px 12px;border-bottom:1px solid #e6ebf2;vertical-align:top}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7fb;padding:12px;font-size:13px}
dl{display:grid;grid-template-columns:170px 1fr;gap:10px}dt{color:#58677f}dd{margin:0;overflow-wrap:anywhere}
.actions{font-size:14px}.actions li{margin:7px 0}code{overflow-wrap:anywhere}
details:target{outline:2px solid #487ed0}td:first-child{min-width:100px}
@media(max-width:650px){main{padding:0 12px}dl{grid-template-columns:1fr}dd{margin-bottom:10px}td,th{padding:8px 5px}}
"""


def page(title, body):
    return (f"<!doctype html><html lang='en'><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{STYLE}</style><main><h1>{escape(title)}</h1>"
            + body + "</main></html>")


def tool_exit(action):
    try:
        returned = json.loads(action.get("output") or "")
    except (TypeError, ValueError):
        return None
    value = returned.get("exit_code") if isinstance(returned, dict) else None
    return value if type(value) is int else None


def action_title(action):
    inputs = action.get("input") or {}
    if not isinstance(inputs, dict):
        return str(inputs)[:160]
    return str(next((inputs[key] for key in ("command", "path", "file_path", "pattern")
                     if key in inputs), action.get("name", "tool")))[:1600]


def excerpt(action):
    value = action.get("output") or ""
    try:
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            value = next((parsed[key] for key in ("output", "content", "stdout", "stderr")
                          if isinstance(parsed.get(key), str)), value)
    except (TypeError, ValueError):
        pass
    text = str(value)
    return text if len(text) <= 900 else (
        "… " + text[-900:] if action.get("is_error") else text[:900] + " …")


def execution_model(label, variants, events, tools):
    """Associate declared scopes with observed actions, retaining multi-variant calls."""
    catalog = {row["id"]: {**row, "attempts": []} for row in variants}
    strict = bool(catalog)
    attempts, memberships = {}, {}
    current = None
    pending_tools, pending_commands = set(), set()
    notices = []
    tool_refs = {identity: f"T{index:04d}" for index, identity in enumerate(tools, 1)}

    def attach(ref, scope):
        if scope is not None:
            memberships.setdefault(ref, set()).add(scope)

    for event in events:
        kind = event.get("type")
        if kind == "phase" and event.get("scenario_id"):
            scenario = event["scenario_id"]
            if strict and scenario not in catalog:
                notices.append(f"Unknown variant announcement: {scenario}")
                current = None
                continue
            catalog.setdefault(scenario, {"id": scenario, "label": scenario, "expected": "", "attempts": []})
            key = (scenario, event.get("attempt", 1))
            if key not in attempts:
                attempts[key] = {"number": key[1], "started_at": event["timestamp"], "finished_at": None,
                                 "expected": catalog[scenario].get("expected", ""), "observed": "",
                                 "cleanup": "", "agent_outcome": "not reported", "milestones": []}
                catalog[scenario]["attempts"].append(attempts[key])
            attempt = attempts[key]
            for name in ("expected", "observed", "cleanup"):
                if event.get(name):
                    attempt[name] = event[name]
            attempt["milestones"].append({key: event.get(key) for key in ("timestamp", "phase", "label")})
            current = key
            for ref in (*pending_commands, *pending_tools):
                attach(ref, current)
            if event.get("outcome"):
                attempt["agent_outcome"] = event["outcome"]
                attempt["finished_at"] = event["timestamp"]
                current = None
        elif kind == "phase" and event.get("origin") == "agent-announced" and event.get("phase") in {"preflight", "setup", "report"}:
            current = None
        elif kind == "tool_use":
            ref = tool_refs.get(event.get("tool_call_id"))
            if ref:
                attach(ref, current)
                if event.get("name") == "terminal":
                    pending_tools.add(ref)
        elif kind == "tool_result":
            pending_tools.discard(tool_refs.get(event.get("tool_call_id")))
        elif kind == "command_started":
            ref = event["command_id"]
            pending_commands.add(ref)
            attach(ref, current)
        elif kind == "command_finished":
            pending_commands.discard(event["command_id"])

    actions = {}
    for identity, action in tools.items():
        ref = tool_refs[identity]
        actions[ref] = {"id": ref, "kind": "tool", "name": action.get("name", "unknown"),
                        "title": action_title(action), "exit_code": tool_exit(action),
                        "error": bool(action.get("is_error")), "completed": bool(action.get("completed")),
                        "excerpt": excerpt(action), "path": f"actions/{ref}.json"}
    for event in events:
        if event.get("type") == "command_started":
            ref = event["command_id"]
            actions[ref] = {"id": ref, "kind": "ssh", "name": "SSH command", "title": event["command"][:200],
                            "exit_code": None, "error": False, "completed": False,
                            "excerpt": "", "path": f"actions/{ref}-start.json"}
        elif event.get("type") == "command_finished":
            action = actions[event["command_id"]]
            action.update(exit_code=event.get("exit_code"), completed=True,
                          error=bool(event.get("exit_code") or event.get("cancelled")),
                          path=f"actions/{event['command_id']}-result.json")
    issues = [action for action in actions.values() if action["kind"] == "tool" and (
              action["exit_code"] not in (None, 0) or not action["completed"]
              or action["error"] and action["name"] == "terminal")]
    transport_issues = [action["id"] for action in actions.values() if action["kind"] == "ssh" and (
                        action["exit_code"] not in (None, 0) or not action["completed"] or action["error"])]
    for key, attempt in attempts.items():
        selected = [ref for ref in actions if key in memberships.get(ref, ())]
        attempt["actions"] = selected
        attempt["issues"] = [action["id"] for action in issues if action["id"] in selected]
        attempt["execution"] = ("attention" if attempt["issues"] else
                                "recorded" if selected else "no linked execution")
        attempt["duration_seconds"] = None
        if attempt["finished_at"]:
            try:
                attempt["duration_seconds"] = max(0, round((
                    datetime.fromisoformat(attempt["finished_at"]) -
                    datetime.fromisoformat(attempt["started_at"])).total_seconds(), 1))
            except ValueError:
                pass
    assessments = [event for event in events if event.get("type") == "agent_assessment"]
    assessment = assessments[-1] if assessments else {}
    terminal_phases = [event["phase"] for event in events if event.get("type") == "phase"
                       and event.get("phase") in {"error", "cancelled"}]
    return {"story_id": label, "agent_verdict": assessment.get("verdict") or "unavailable",
            "state": assessment.get("state") or (terminal_phases[-1] if terminal_phases else "unfinished"),
            "variants": list(catalog.values()),
            "announced_variants": sum(bool(row["attempts"]) for row in catalog.values()),
            "reported_variants": sum(bool(row["attempts"] and row["attempts"][-1]["finished_at"])
                                     for row in catalog.values()),
            "actions": actions, "issues": [action["id"] for action in issues],
            "transport_issues": transport_issues,
            "nonzero_exit_codes": sorted({action["exit_code"] for action in issues
                                         if action["exit_code"] not in (None, 0)}),
            "unassigned_actions": [ref for ref in actions if ref not in memberships],
            "notices": list(dict.fromkeys(notices)),
            "assessment": "agent assessment; scope, observations and cleanup are agent-announced"}


def action_link(action):
    return f"<a href='journal.html#{action['id']}'>{action['id']}</a>"


def action_status(action):
    if not action["completed"]:
        return "unfinished"
    if action["exit_code"] is not None:
        return f"exit {action['exit_code']}"
    return "tool error" if action["error"] else "returned"


def intent_only(action):
    lines = [line for line in action["excerpt"].splitlines() if line.strip()]
    return bool(lines) and all(line.startswith("FONE_AGENT_MILESTONE ") for line in lines)


def scenario_html(model):
    variants = model["variants"]
    issue_count = len(model["issues"])
    body = (f"<div class='panel metrics'><span>Agent assessment: <b>{escape(model['agent_verdict'])}</b></span>"
            f"<span>Session: {escape(model['state'])}</span>"
            f"<span>Variant outcomes reported: {model['reported_variants']}/{len(variants)}</span>"
            f"<span class='badge{' attention' if issue_count else ''}'>Runtime remarks: {issue_count}"
            f" · exit codes: {', '.join(map(str, model['nonzero_exit_codes'])) or 'none'}</span></div>"
            "<p class='muted'>Variant scopes, observations and cleanup are announced by the agent. "
            "Runtime observations and raw responses are linked separately. Acceptance criteria are not independently validated.</p>")
    if model["notices"]:
        body += "<div class='panel attention'>" + "<br>".join(map(escape, model["notices"])) + "</div>"
    body += "<h2>Variants</h2>"
    if not variants:
        body += "<div class='panel'>No structured variants were announced. Recorded activity is available in the full journal.</div>"
    for variant in variants:
        attempts = variant["attempts"]
        outcome = attempts[-1]["agent_outcome"] if attempts else "not reported"
        body += (f"<details><summary>{escape(variant.get('label', variant['id']))}"
                 f" <span class='badge'>{escape(outcome)}</span> · {len(attempts)} attempt(s)</summary>"
                 f"<p class='muted'>Variant ID: {escape(variant['id'])}</p>")
        if not attempts:
            body += "<p>No scoped execution was announced for this planned variant.</p>"
        for attempt in attempts:
            body += (f"<section><h3>Attempt {attempt['number']} "
                     f"<span class='badge{' attention' if attempt['issues'] else ''}'>{escape(attempt['execution'])}</span></h3><dl>")
            for title, value in (("Expected", attempt["expected"]), ("Observed · agent", attempt["observed"]),
                                 ("Assessment · agent", attempt["agent_outcome"]), ("Cleanup · agent", attempt["cleanup"]),
                                 ("Started (UTC)", attempt["started_at"]), ("Finished (UTC)", attempt["finished_at"]),
                                 ("Elapsed", f"{attempt['duration_seconds']} s" if attempt["duration_seconds"] is not None else "")):
                body += f"<dt>{title}</dt><dd>{escape(str(value or 'not reported'))}</dd>"
            body += "</dl>"
            linked = [model["actions"][ref] for ref in attempt["actions"]]
            relevant = sorted((action for action in linked if action["kind"] == "tool" and not intent_only(action)),
                              key=lambda action: (not action["error"], action["name"] != "terminal"))
            for action in relevant[:3]:
                body += (f"<div class='panel actions'>{action_link(action)} · {escape(action['name'])}"
                         f" · {action_status(action)}"
                         f"<pre>{escape(action['title'])}</pre><p class='muted'>Response excerpt · full response in the linked journal</p>"
                         f"<pre>{escape(action['excerpt'])}</pre></div>")
            body += f"<details><summary>All linked actions ({len(linked)}) and milestones</summary><ul class='actions'>"
            for action in linked:
                body += (f"<li>{action_link(action)} · {escape(action['name'])} · {escape(action['title'])}"
                         f" · {action_status(action)}</li>")
            body += "</ul>"
            for milestone in attempt["milestones"]:
                body += f"<p>{escape(milestone['timestamp'])} · {escape(milestone['phase'])} · {escape(milestone['label'])}</p>"
            body += "</details></section>"
        body += "</details>"
    if issue_count:
        body += f"<details><summary>Runtime observations requiring review ({issue_count})</summary><ul>"
        for ref in model["issues"]:
            action = model["actions"][ref]
            body += (f"<li>{action_link(action)} · {action_status(action)}"
                     f" · {escape(action['title'])}</li>")
        body += "</ul><p>Errors and nonzero exits can include diagnostic probes; they do not automatically change the agent assessment.</p></details>"
    if model["transport_issues"]:
        body += (f"<details><summary>SSH transport diagnostics ({len(model['transport_issues'])})</summary>"
                 "<p>Includes helper probes and session shutdown. These records are separate from tool outcomes.</p><ul>")
        for ref in model["transport_issues"]:
            action = model["actions"][ref]
            body += f"<li>{action_link(action)} · {action_status(action)} · {escape(action['title'])}</li>"
        body += "</ul></details>"
    body += (f"<p class='muted'>Activity without an explicit variant scope: {len(model['unassigned_actions'])} actions.</p>"
             "<p><a href='journal.html'>Full execution journal</a> · "
             "<a href='execution.json'>Structured execution data</a> · <a href='events.jsonl'>Raw events</a></p>")
    return body


def scenario_markdown(model, prefix):
    lines = [f"### {model['story_id']}",
             f"Agent assessment: **{model['agent_verdict']}** · Session: {model['state']} · "
             f"Runtime remarks: **{len(model['issues'])}** · "
             f"Exit codes: {', '.join(map(str, model['nonzero_exit_codes'])) or 'none'}.",
             f"Open <code>{prefix}index.html</code> in the downloaded artifact for variants, attempts and linked evidence.",
             "Variant observations and cleanup are agent-announced; acceptance criteria are not independently validated.",
             "| Variant | Agent assessment | Attempts | Runtime remarks |", "| --- | --- | --- | --- |"]
    for variant in model["variants"]:
        attempts = variant["attempts"]
        text = lambda value: escape(str(value)).replace("|", "&#124;").replace("\n", " ")
        lines.append(f"| {text(variant['id'])} | {attempts[-1]['agent_outcome'] if attempts else 'not reported'} "
                     f"| {len(attempts)} | {sum(len(attempt['issues']) for attempt in attempts)} |")
    if not model["variants"]:
        lines.append("\nNo structured variants were announced; see the full execution journal.")
    if model["issues"]:
        lines.append("\n<details><summary>Nonzero exits and unfinished actions</summary>\n")
        for ref in model["issues"]:
            action = model["actions"][ref]
            title = escape(action["title"]).replace("\n", " ").replace("|", "&#124;")
            lines.append(f"- {ref}: {action_status(action)} · {title}")
        lines.append("\n</details>")
    return "\n\n".join(lines[:4]) + "\n\n" + "\n".join(lines[4:]) + "\n"


def suite_html(cases, state, verdict, metadata=None):
    metadata = metadata or {}
    body = (f"<p>Session: <b>{escape(state)}</b> · Agent assessment: <b>{escape(verdict)}</b></p>"
            "<p class='muted'>Agent assessments are not independently verified. Expand a story to inspect variants and attempts.</p>")
    identity = [(label, metadata.get(key)) for label, key in
                (("Run", "run_id"), ("Source revision", "revision"), ("DUT", "place"))]
    if any(value for _, value in identity):
        body = ("<div class='panel'>" + " · ".join(
            f"{label}: <code>{escape(str(value))}</code>" for label, value in identity if value)
                + "</div>" + body)
    for case in cases:
        trace = case.get("trace") or {}
        variants = trace.get("variants") or [
            {"id": row["id"], "agent_outcome": "not reported", "attempts": 0, "runtime_issues": 0}
            for row in case.get("variants", [])]
        path = case.get("report_path", "").removesuffix("report.md") + "trace/index.html"
        body += (f"<details><summary>{escape(case['id'])} <span class='badge'>{escape(case.get('verdict') or 'unavailable')}</span>"
                 f" · {escape(case['state'])} · variant outcomes reported {trace.get('reported_variants', 0)}/{len(variants)}"
                 f" · runtime remarks {trace.get('runtime_issues', 0)}"
                 f" · exit codes: {', '.join(map(str, trace.get('nonzero_exit_codes', []))) or 'none'}</summary>")
        if case.get("detail"):
            body += f"<p>{escape(case['detail'])}</p>"
        if variants:
            body += "<table><tr><th>Variant</th><th>Agent assessment</th><th>Attempts</th><th>Runtime remarks</th></tr>"
            for row in variants:
                body += (f"<tr><td>{escape(row['id'])}</td><td>{escape(row['agent_outcome'])}</td>"
                         f"<td>{row['attempts']}</td><td>{row['runtime_issues']}</td></tr>")
            body += "</table>"
        if trace:
            body += f"<p><a href='{escape(path, quote=True)}'>Open variants, attempts and evidence</a></p>"
        body += "</details>"
    title = "Agent test run" + (" · " + str(metadata["run_id"]) if metadata.get("run_id") else "")
    return page(title, body)
