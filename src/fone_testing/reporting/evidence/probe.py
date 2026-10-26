"""Export sanitized probe metadata; raw console captures stay on the lab host."""
from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path
import re
import shutil
import tempfile
from fone_testing.reporting.evidence.files import open_readonly


class EvidenceError(ValueError):
    pass


DEFAULT_CREDENTIALS = re.compile(r"^[^\r\n]*\bdefault[ \t]+credentials\b[^\r\n]*", re.I | re.M)


def scrub_text(text, secrets=()):
    """Mask literal secrets, including multiline values, and credential notices."""
    if isinstance(secrets, str):
        secrets = (secrets,)
    ranges = [(match.start(), match.end()) for match in DEFAULT_CREDENTIALS.finditer(text)]
    for secret in secrets:
        if isinstance(secret, str) and secret:
            ranges.extend((match.start(), match.end())
                          for match in re.finditer(re.escape(secret), text))
    # Match against the original text: replacing a short secret first must not
    # hide a longer secret or the "Default credentials" marker from detection.
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    output, cursor = [], 0
    for start, end in merged:
        output.extend((text[cursor:start], "[redacted]"))
        cursor = end
    output.append(text[cursor:])
    return "".join(output)


def scrub_json(value, secrets=()):
    """Preserve JSON keys and types while masking sensitive values recursively."""
    secrets = (secrets,) if isinstance(secrets, str) else tuple(secrets)
    if isinstance(value, dict):
        return {key: ("[redacted]" if any(word in key.lower() for word in
                     ("password", "token", "secret")) else scrub_json(item, secrets))
                for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_json(item, secrets) for item in value]
    if isinstance(value, str):
        return scrub_text(value, secrets)
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceError("Duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_value):
    raise EvidenceError("Non-finite JSON number")


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise EvidenceError("Non-finite JSON number")
    return value


def parse_object(text, label):
    try:
        value = json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant,
                           parse_float=finite_float)
        if not isinstance(value, dict):
            raise EvidenceError("Expected a JSON object")
        return value
    except (ValueError, RecursionError):
        # Do not include parser messages or malformed source bytes in errors.
        raise EvidenceError(f"Invalid JSON object in {label}") from None


def files_without_symlinks(root):
    """Count omitted files without following any directory or file symlinks."""
    for current, directories, filenames in os.walk(root, followlinks=False):
        for name in list(directories):
            path = Path(current) / name
            if path.is_symlink():
                directories.remove(name)
                yield path
        for name in filenames:
            yield Path(current) / name


def lease_identity(lease):
    if not isinstance(lease, dict) or not isinstance(lease.get("lease"), str) or not lease["lease"]:
        raise EvidenceError("Probe evidence requires an identified lease")
    duts = lease.get("duts")
    if not isinstance(duts, list) or not duts:
        raise EvidenceError("Probe evidence requires leased DUTs")
    places, names = [], set()
    for dut in duts:
        if not isinstance(dut, dict) or dut.get("kind") != "probe":
            raise EvidenceError("Probe evidence requires real probe DUTs")
        place, name = dut.get("place"), dut.get("name")
        if (not isinstance(place, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", place)
                or not isinstance(name, str) or not name or name in names or place in places):
            raise EvidenceError("Invalid or duplicate leased DUT identity")
        places.append(place)
        names.add(name)
    return lease["lease"], places


def event_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed
    except (AttributeError, TypeError, ValueError):
        raise EvidenceError("Probe metadata requires timezone-aware timestamps") from None


def export_probe_events(source, destination, secrets=(), *, lease=None):
    """Atomically publish only sanitized per-DUT session.json and events.jsonl.

    Destination must be absent or empty. The returned manifest contains relative
    exported paths, an omitted_file_count, and sanitized fault event records
    carrying source_file. Raw captures and rotations are deliberately omitted.
    Every DUT in the required lease contract must have matching job metadata and
    an event stream beginning at session-start. Missing or invalid evidence
    aborts the entire export; absence can never mean an absence of faults.
    """
    source, destination = Path(source), Path(destination)
    secrets = (secrets,) if isinstance(secrets, str) else tuple(secrets)
    lease_id, places = lease_identity(lease)
    if source.is_symlink() or not source.is_dir():
        raise EvidenceError("Probe source must be a real directory")
    if destination.is_symlink() or (destination.exists()
            and (not destination.is_dir() or any(destination.iterdir()))):
        raise EvidenceError("Probe destination must be absent or empty")
    if source.resolve() == destination.resolve() or source.resolve() in destination.resolve().parents:
        raise EvidenceError("Probe destination must be outside the source")
    all_files = list(files_without_symlinks(source))
    selected = []
    for place in places:
        dut = source / place
        if dut.is_symlink() or not dut.is_dir():
            raise EvidenceError(f"Missing real probe evidence directory for {place}")
        for name in ("session.json", "events.jsonl"):
            path = dut / name
            if path.is_symlink() or not path.is_file():
                raise EvidenceError(f"Missing real probe metadata: {place}/{name}")
            selected.append(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".probe-evidence-", dir=destination.parent))
    exported, faults, sessions = [], [], {}
    started = {}
    try:
        for path in selected:
            relative = path.relative_to(source)
            try:
                # Do not follow a file replaced by a symlink since selection.
                descriptor = open_readonly(path)
                with os.fdopen(descriptor, encoding="utf-8") as stream:
                    raw = stream.read()
            except (OSError, UnicodeError):
                raise EvidenceError(f"Cannot read probe metadata: {relative}") from None
            target = temporary / relative
            target.parent.mkdir(exist_ok=True)
            place = relative.parts[0]
            if path.name == "session.json":
                value = parse_object(raw, str(relative))
                if (value.get("lease") != lease_id or value.get("place") != place
                        or value.get("phase") != "job" or not isinstance(value.get("id"), str)
                        or not value["id"]):
                    raise EvidenceError(f"Probe session does not match leased DUT: {place}")
                sessions[place] = value["id"]
                started[place] = event_time(value.get("started"))
                rendered = json.dumps(scrub_json(value, secrets), indent=2) + "\n"
            else:
                records = []
                for number, line in enumerate(raw.splitlines(), 1):
                    if not line.strip():
                        continue
                    value = parse_object(line, f"{relative}, line {number}")
                    if not isinstance(value.get("event"), str) or not value["event"]:
                        raise EvidenceError(f"Missing event type in {relative}, line {number}")
                    if not records and (value["event"] != "session-start" or value.get("phase") != "job"):
                        raise EvidenceError(f"Probe event history lacks session-start: {place}")
                    if records and value["event"] == "session-start":
                        raise EvidenceError(f"Probe event history contains another session: {place}")
                    if (event_time(value.get("at")) < started[place]
                            or ("lease" in value and value["lease"] != lease_id)
                            or ("session" in value and value["session"] != sessions[place])):
                        raise EvidenceError(f"Probe event does not match leased session: {place}, line {number}")
                    sanitized = scrub_json(value, secrets)
                    if value.get("event") == "fault":
                        faults.append({**sanitized, "source_file": relative.as_posix()})
                    records.append(json.dumps(sanitized))
                if not records:
                    raise EvidenceError(f"Probe event history is empty: {place}")
                rendered = "\n".join(records) + ("\n" if records else "")
            target.write_text(rendered, encoding="utf-8")
            exported.append(relative.as_posix())
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"files": exported, "omitted_file_count": len(all_files) - len(selected), "faults": faults,
            "lease": lease_id, "sessions": sessions}
