"""Export sanitized probe metadata; raw console captures stay on the lab host."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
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
MAX_SEGMENTS = 32  # fo-lab includes the active journal in this limit.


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


@contextmanager
def journal_segments(path, *, since_inode=None):
    """Pin the active journal first, then yield retained files oldest first."""
    with ExitStack() as stack:
        def segment(file):
            stream = stack.enter_context(os.fdopen(open_readonly(file), 'rb'))
            return stream, os.fstat(stream.fileno())

        active = segment(path)
        segments = [active]
        if active[1].st_ino != since_inode:
            suffixes = (p.name.removeprefix(path.name + '.') for p in path.parent.glob(path.name + '.*'))
            oldest = max((int(s) for s in suffixes if s.isdecimal()), default=0)
            if oldest >= MAX_SEGMENTS:
                raise EvidenceError('Too many console journal segments')
            for index in range(1, oldest + 1):
                try:
                    prior = segment(path.with_name(f'{path.name}.{index}'))
                except FileNotFoundError:
                    raise EvidenceError('Gap in console journal segments') from None
                segments.append(prior)
                if prior[1].st_ino == since_inode:
                    break
            else:
                if since_inode is not None:
                    raise EvidenceError('Lost console journal cursor')
            if path.stat().st_ino != active[1].st_ino:
                raise EvidenceError('Console journal rotated while opening segments')
        yield segments[::-1]


def journal_rows(segments, *, allow_partial=False):
    """Apply the byte and record limits to the whole snapshot."""
    if sum(info.st_size - stream.tell() for stream, info in segments) > MAX_EVENT_BYTES:
        raise EvidenceError('Console journal exceeds size limit')
    count = 0
    for stream, info in segments:
        before = count
        offset = stream.tell()
        while offset < info.st_size:
            line = stream.readline(min(MAX_EVENT_LINE_BYTES + 1, info.st_size - offset))
            if not line or len(line) > MAX_EVENT_LINE_BYTES:
                raise EvidenceError('Truncated or oversized console journal record')
            if not line.endswith(b'\n'):
                if allow_partial and stream is segments[-1][0]:
                    stream.seek(offset)
                    return
                raise EvidenceError('Incomplete console journal record')
            offset += len(line)
            if not line.strip():
                continue
            count += 1
            if count > MAX_EVENTS:
                raise EvidenceError('Console journal exceeds record limit')
            yield count, parse_object(line.decode('utf-8'), f'events.jsonl, line {count}')
        if not allow_partial and count == before:
            raise EvidenceError('Empty console journal segment')


def export_probe_events(source, destination, secrets=(), *, lease=None):
    """Atomically publish sanitized session metadata and one ordered journal per DUT."""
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
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".probe-evidence-", dir=destination.parent))
    exported, faults, sessions = [], [], {}
    try:
        for place in places:
            dut = source / place
            if dut.is_symlink() or not dut.is_dir():
                raise EvidenceError(f"Missing real probe evidence directory for {place}")
            target = temporary / place
            target.mkdir()
            with os.fdopen(open_readonly(dut / "session.json"), "rb") as stream:
                raw = stream.read(MAX_SESSION_BYTES + 1)
            if len(raw) > MAX_SESSION_BYTES:
                raise EvidenceError("Probe session metadata exceeds size limit")
            session = parse_object(raw.decode("utf-8"), f"{place}/session.json")
            if (session.get("lease") != lease_id or session.get("place") != place
                    or session.get("phase") != "job" or not isinstance(session.get("id"), str)
                    or not session["id"]):
                raise EvidenceError(f"Probe session does not match leased DUT: {place}")
            sessions[place] = session["id"]
            started = event_time(session.get("started"))
            rendered = json.dumps(scrub_json(session, secrets), indent=2) + "\n"
            (target / "session.json").write_text(rendered, encoding="utf-8")

            relative = f"{place}/events.jsonl"
            with (journal_segments(dut / "events.jsonl") as segments,
                  (target / "events.jsonl").open("w", encoding="utf-8") as output):
                for number, value in journal_rows(segments):
                    event = value.get("event")
                    if not isinstance(event, str) or not event:
                        raise EvidenceError(f"Missing event type in {relative}, line {number}")
                    if number == 1 and (event != "session-start" or value.get("phase") != "job"):
                        raise EvidenceError(f"Probe event history lacks session-start: {place}")
                    if number > 1 and event == "session-start":
                        raise EvidenceError(f"Probe event history contains another session: {place}")
                    if (event_time(value.get("at")) < started or value.get("lease", lease_id) != lease_id
                            or value.get("session", session["id"]) != session["id"]):
                        raise EvidenceError(f"Probe event does not match leased session: {place}, line {number}")
                    sanitized = scrub_json(value, secrets)
                    if event == "fault":
                        if len(faults) >= MAX_FAULTS:
                            raise EvidenceError("Probe faults exceed record limit")
                        faults.append({**sanitized, "source_file": relative})
                    output.write(json.dumps(sanitized) + "\n")
            exported.extend((f"{place}/session.json", relative))
        os.replace(temporary, destination)
    except (OSError, UnicodeError):
        raise EvidenceError(f"Cannot export probe metadata for {place}") from None
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"files": exported, "omitted_file_count": file_count - len(exported), "faults": faults,
            "lease": lease_id, "sessions": sessions}
