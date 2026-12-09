"""Export sanitized probe metadata; raw console captures stay on the lab host."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
import re
import shutil
import tempfile
from fone_testing.reporting.evidence import strict_json
from fone_testing.reporting.evidence.files import open_readonly
from fone_testing.reporting.evidence.redaction import scrub_json


MAX_SESSION_BYTES = 1024 * 1024
MAX_EVENT_LINE_BYTES = 256 * 1024
MAX_EVENT_BYTES = 32 * 1024 * 1024
MAX_EVENTS = 100_000
MAX_FAULTS = 1000


class EvidenceError(ValueError):
    pass


def parse_object(text, label):
    try:
        value = strict_json.loads(text)
    except ValueError:
        # Do not include parser messages or malformed source bytes in errors.
        raise EvidenceError(f"Invalid JSON object in {label}") from None
    if not isinstance(value, dict):
        raise EvidenceError(f"Invalid JSON object in {label}")
    return value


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
    file_count = sum(1 for _ in files_without_symlinks(source))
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
            target = temporary / relative
            target.parent.mkdir(exist_ok=True)
            place = relative.parts[0]
            if path.name == "session.json":
                try:
                    with os.fdopen(open_readonly(path), 'rb') as stream:
                        raw = stream.read(MAX_SESSION_BYTES + 1)
                    if len(raw) > MAX_SESSION_BYTES:
                        raise EvidenceError('Probe session metadata exceeds size limit')
                    value = parse_object(raw.decode('utf-8'), str(relative))
                except (OSError, UnicodeError):
                    raise EvidenceError(f'Cannot read probe metadata: {relative}') from None
                if (value.get("lease") != lease_id or value.get("place") != place
                        or value.get("phase") != "job" or not isinstance(value.get("id"), str)
                        or not value["id"]):
                    raise EvidenceError(f"Probe session does not match leased DUT: {place}")
                sessions[place] = value["id"]
                started[place] = event_time(value.get("started"))
                rendered = json.dumps(scrub_json(value, secrets), indent=2) + "\n"
            else:
                total, number = 0, 0
                try:
                    with os.fdopen(open_readonly(path), 'rb') as stream, target.open('w', encoding='utf-8') as output:
                        while line := stream.readline(MAX_EVENT_LINE_BYTES + 1):
                            total += len(line)
                            if len(line) > MAX_EVENT_LINE_BYTES or total > MAX_EVENT_BYTES:
                                raise EvidenceError('Probe events exceed size limit')
                            if not line.strip():
                                continue
                            number += 1
                            if number > MAX_EVENTS:
                                raise EvidenceError('Probe events exceed record limit')
                            line = line.decode('utf-8')
                            value = parse_object(line, f"{relative}, line {number}")
                            if not isinstance(value.get("event"), str) or not value["event"]:
                                raise EvidenceError(f"Missing event type in {relative}, line {number}")
                            if number == 1 and (value["event"] != "session-start" or value.get("phase") != "job"):
                                raise EvidenceError(f"Probe event history lacks session-start: {place}")
                            if number > 1 and value["event"] == "session-start":
                                raise EvidenceError(f"Probe event history contains another session: {place}")
                            if (event_time(value.get("at")) < started[place]
                                    or ("lease" in value and value["lease"] != lease_id)
                                    or ("session" in value and value["session"] != sessions[place])):
                                raise EvidenceError(f"Probe event does not match leased session: {place}, line {number}")
                            sanitized = scrub_json(value, secrets)
                            if value.get("event") == "fault":
                                if len(faults) >= MAX_FAULTS:
                                    raise EvidenceError('Probe faults exceed record limit')
                                faults.append({**sanitized, "source_file": relative.as_posix()})
                            output.write(json.dumps(sanitized) + '\n')
                except (OSError, UnicodeError):
                    raise EvidenceError(f'Cannot read probe metadata: {relative}') from None
                if not number:
                    raise EvidenceError(f"Probe event history is empty: {place}")
            if path.name == 'session.json':
                target.write_text(rendered, encoding='utf-8')
            exported.append(relative.as_posix())
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"files": exported, "omitted_file_count": file_count - len(selected), "faults": faults,
            "lease": lease_id, "sessions": sessions}
