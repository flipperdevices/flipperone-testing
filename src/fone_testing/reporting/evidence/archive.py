"""Package sanitized run evidence as one ZIP and its index, the report's global attachments."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

from fone_testing.reporting.evidence.probe import MAX_EVENT_BYTES, event_time, lease_identity, parse_object
from fone_testing.reporting.allure.inputs import Evidence
from .redaction import REDACTED, is_sensitive_key
from .files import MAX_FILE, MAX_TOTAL, SanitizationError, read_file
from .sanitize import RAW_CAPTURE

TEXT_SUFFIXES = {'.json', '.jsonl', '.log', '.txt', '.csv', '.xml', '.svg'}
CAPTURE = re.compile(r'^(cpu-console|mcu-cli|mcu-log|probe-cli|programmer-mcu|programmer-linux)\.(rx|tx|stderr)\.bin(?:\.(\d+))?$')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
MAX_ENTRIES = 2048
DIAGNOSTIC_DIRS = {'debug-probe-events', 'diagnostic-transcripts', 'diagnostics'}


def transcripts(source, destination, sanitizer, *, lease):
    """Decode retained streams; scrub complete rotations before splitting output.

    Binary captures stay on the host. Never read streams outside the matched
    lease. The caller collects session/events first, which validates their start.
    """
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or destination.is_symlink():
        raise SanitizationError('Symlink evidence is not permitted')
    source, destination = source.resolve(), destination.resolve()
    lease_id, places = lease_identity(lease)
    if destination.exists():
        raise SanitizationError('Transcript destination must be absent')
    output, total = {}, 0
    for place in places:
        directory = source / place
        meta = parse_object(read_file(directory / 'session.json').decode(), 'probe session')
        if meta.get('lease') != lease_id or meta.get('place') != place or meta.get('phase') != 'job':
            raise SanitizationError('Transcript session does not match leased DUT')
        event_time(meta.get('started'))
        groups = defaultdict(list)
        for path in directory.iterdir():
            match = CAPTURE.fullmatch(path.name)
            if match:
                body = read_file(path)
                total += len(body)
                if total > MAX_TOTAL:
                    raise SanitizationError('Diagnostic transcripts exceed total size limit')
                groups[match[1], match[2]].append((int(match[3] or 0), body))
        for (channel, direction), segments in sorted(groups.items()):
            # .2 is older than .1, which is older than the active file.
            body = b''.join(body for _, body in sorted(segments, reverse=True))
            text = sanitizer.clean_text(ANSI.sub('', body.decode('utf-8', errors='replace')))
            label = {'rx': 'received', 'tx': 'sent', 'stderr': 'errors'}[direction]
            name = f'{place}/{channel}-{label}.txt'
            output[name] = text
    destination.mkdir(parents=True)
    for name, text in output.items():
        target = destination / name
        target.parent.mkdir(exist_ok=True)
        target.write_text(text)
    return {'files': sorted(output), 'sanitized': True, 'raw_binary_exported': False,
            'rotation_policy': 'All retained segments, oldest first; older pruned data is unavailable.'}


def clean_body(name, body, sanitizer):
    text = body.decode('utf-8', errors='replace')
    if name.endswith('.json'):
        try:
            value = sanitizer.clean_json(json.loads(text))
        except ValueError:
            # An interrupted command leaves partial JSON; a tool may print NaN.
            # One such diagnostic must not cost the whole report: retain it as text.
            return name + '.txt', sanitizer.clean_text(text).encode()
        return name, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    if name.endswith('.jsonl'):
        try:
            rows = [sanitizer.clean_json(json.loads(line)) for line in text.splitlines() if line.strip()]
        except ValueError:
            return name + '.txt', sanitizer.clean_text(text).encode()
        return name, ''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in rows).encode()
    if name.endswith('.svg'):
        return name, sanitizer.clean_svg(text).encode()
    if name.endswith('.xml'):
        if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise SanitizationError('XML entities are not permitted')
        try:
            tree = ET.fromstring(text)
        except ET.ParseError:
            return name + '.txt', sanitizer.clean_text(text).encode()
        for element in tree.iter():
            if is_sensitive_key(element.tag):
                element.clear()
                element.text = REDACTED
            else:
                element.text = sanitizer.clean_text(element.text) if element.text else element.text
            element.tail = sanitizer.clean_text(element.tail) if element.tail else element.tail
            element.attrib.update(sanitizer.clean_json(element.attrib))
        return name, ET.tostring(tree, encoding='utf-8')
    return name, sanitizer.clean_text(ANSI.sub('', text)).encode()


def file_limit(name):
    if re.fullmatch(r'runner/(?:diagnostics/console-final/)?debug-probe-events/[^/]+/events\.jsonl', name):
        return MAX_EVENT_BYTES
    return MAX_FILE


def package(results, native, output, sanitizer, *, session_sources=()):
    """Publish all collected diagnostics, with an index and no extra test cases."""
    results, native, output = Path(results), Path(native), Path(output)
    selected, omitted = {}, []
    total = 0

    def add(name, body):
        nonlocal total
        if name in selected:
            raise SanitizationError('Duplicate evidence path')
        total += len(body)
        if total > MAX_TOTAL or len(selected) >= MAX_ENTRIES:
            raise SanitizationError('Run evidence exceeds publication limits')
        selected[name] = body

    for current, dirs, files in os.walk(results, followlinks=False):
        relative = Path(current).relative_to(results)
        dirs[:] = [d for d in dirs if (relative == Path('.') and d in DIAGNOSTIC_DIRS)
                   or (relative.parts and relative.parts[0] in DIAGNOSTIC_DIRS)]
        for d in dirs:
            if (Path(current) / d).is_symlink():
                raise SanitizationError('Symlink evidence is not permitted')
        for filename in sorted(files):
            path = Path(current) / filename
            name = path.relative_to(results).as_posix()
            if path.suffix not in TEXT_SUFFIXES or RAW_CAPTURE.search(name) or filename == 'lease.json':
                omitted.append({'path': name, 'reason': 'Not a publishable text diagnostic; DUT archive contents are expanded below.'})
                continue
            entry = 'runner/' + name
            add(entry, read_file(path, limit=file_limit(entry)))
    evidence = Evidence(results, select_dut=lambda name:
                        name.startswith('results/') and Path(name).suffix in TEXT_SUFFIXES
                        and not RAW_CAPTURE.search(name))
    for name, body in sorted(evidence.dut.items()):
        add('dut/' + name, body)
    # Native records and their explicit attachments are also part of the download.
    # They have already passed the native sanitizer; never ingest a general tree.
    for path in sorted(native.iterdir()):
        add('native/' + path.name, read_file(path))
    for index, source in enumerate(session_sources):
        for name in ('fone-run.json', 'fone-metrics.json'):
            path = source / name
            if path.exists():
                add(f'native/session-{index}/{name}', read_file(path))
    for name, body in selected.items():
        if name.endswith(('.json', '.jsonl')):
            try:
                values = [json.loads(body)] if name.endswith('.json') else [json.loads(line) for line in body.splitlines() if line.strip()]
                for value in values:
                    sanitizer.discover(value)
            except (ValueError, UnicodeError):
                pass
        if name.endswith('.xml') and b'<!' not in body:
            try:
                for element in ET.fromstring(body).iter():
                    sanitizer.discover(element.attrib)
                    if is_sensitive_key(element.tag) and element.text:
                        sanitizer.register_secret(element.text)
            except ET.ParseError:
                pass
    cleaned = dict(clean_body(name, body, sanitizer) for name, body in selected.items())
    if len(cleaned) != len(selected):
        raise SanitizationError('Sanitized evidence paths collide')
    if any(len(body) > file_limit(name) for name, body in cleaned.items()) or sum(map(len, cleaned.values())) > MAX_TOTAL:
        raise SanitizationError('Sanitized run evidence exceeds publication limits')
    manifest = {'schema': 1, 'files': [
        {'path': name, 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
        for name, body in sorted(cleaned.items())], 'omitted': omitted,
        'raw_binary_exported': False, 'credentials_redacted': True,
        'scope': 'Collected runner diagnostics, DUT workload files, sanitized probe transcripts and native Allure records. Firmware/tool binaries and host raw captures are excluded.'}
    index = (json.dumps(manifest, indent=2) + '\n').encode()
    output.mkdir()
    (output / 'evidence-index.json').write_bytes(index)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in sorted({**cleaned, 'evidence-index.json': index}.items()):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, body)
    (output / 'run-evidence.zip').write_bytes(packed.getvalue())
    # Keep full diagnostics as a separate download, outside the HTML size budget.
    return {'files': len(cleaned), 'expanded_bytes': sum(map(len, cleaned.values())),
            'zip_bytes': len(packed.getvalue()), 'zip_sha256': hashlib.sha256(packed.getvalue()).hexdigest(),
            'manifest_bytes': len(index), 'manifest_sha256': hashlib.sha256(index).hexdigest(),
            'global_attachments': 0, 'delivery': 'external', 'manifest': 'evidence/evidence-index.json',
            'archive': 'evidence/run-evidence.zip'}
