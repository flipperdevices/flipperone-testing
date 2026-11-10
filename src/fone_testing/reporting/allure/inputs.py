"""Bounded diagnostic inputs for native Allure reporting; no result reconstruction."""
from __future__ import annotations

import csv
from datetime import datetime
import gzip
import io
import math
import os
from pathlib import Path, PurePosixPath
import re
import tarfile

from fone_testing.domains.compute.selftests import SELFTESTS
from fone_testing.reporting.evidence import redaction, strict_json
from fone_testing.reporting.evidence.files import open_readonly
from fone_testing.reporting.evidence.probe import EvidenceError
from fone_testing.reporting.evidence.sanitize import MAX_FILE


MAX_ARCHIVE = 64 * 1024 * 1024


MAX_MEMBERS = 512


MAX_ROWS = 100_000


DUT_NAMES = {
    'baseline.json', 'baseline-kernel-events.json', 'baseline-dmesg.log',
    'cpu.json', 'cpu.log', 'memory.json', 'memory.log', 'memory-stress.log', 'memory-stress.json',
    'storage.json', 'storage-fio.json',
    'selftests.json', 'network-server.json', 'final-check.json', 'final-dmesg.log',
    'new-dmesg.log', 'kernel-events.json', 'network-counters-final.json', 'telemetry.csv',
    *('selftest-' + name.replace('/', '-') + '.log' for name in SELFTESTS),
}


ROOT_JSON = ('summary.json', 'provenance.json', 'candidate.json', 'tools-manifest.json',
             'probe-evidence.json', 'run-origin.json', 'workflow-status.json',
             'before.json', 'after-stress.json', 'after-reboot.json',
             'iperf-forward.json', 'iperf-reverse.json')


class LimitedReader:
    def __init__(self, stream, limit):
        self.stream, self.remaining = stream, limit

    def read(self, size=-1):
        size = self.remaining + 1 if size < 0 else min(size, self.remaining + 1)
        data = self.stream.read(size)
        self.remaining -= len(data)
        if self.remaining < 0:
            raise EvidenceError('Archive exceeds the expanded size limit')
        return data


def safe_relative(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name or '\x00' in name:
        raise EvidenceError('Unsafe evidence path')
    return path.as_posix()


def selected_dut(name):
    path = PurePosixPath(name)
    if path.parts[:1] != ('results',):
        return False
    if len(path.parts) == 2:
        return path.name in DUT_NAMES
    return (len(path.parts) == 4 and path.parts[1] == 'history'
            and re.fullmatch(r'(?:final-check|network-server)-[0-9]+', path.parts[2])
            and path.name in DUT_NAMES)


class Evidence:
    def __init__(self, root, *, select_dut=None):
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise EvidenceError('Results must be an existing real directory')
        self.root = root.resolve()
        self.secrets = set()
        self.dut = {}
        self.select_dut = select_dut or selected_dut
        self.load_dut()

    def read(self, relative, limit=MAX_FILE):
        relative = safe_relative(relative)
        path = self.root
        for part in PurePosixPath(relative).parts:
            path = path / part
            if path.is_symlink():
                raise EvidenceError('Symlinks are not permitted in evidence inputs')
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > limit:
            raise EvidenceError('Evidence file exceeds its size limit or is not regular')
        try:
            with os.fdopen(open_readonly(path), 'rb') as stream:
                data = stream.read(limit + 1)
        except OSError:
            raise EvidenceError('Cannot read evidence file') from None
        if len(data) > limit:
            raise EvidenceError('Evidence file exceeds its size limit')
        return data

    def load_dut(self):
        archive = self.read('dut-evidence.tar.gz', MAX_ARCHIVE)
        if archive is not None:
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(archive)) as compressed:
                    with tarfile.open(fileobj=LimitedReader(compressed, MAX_ARCHIVE), mode='r|') as source:
                        total, count, seen = 0, 0, set()
                        for item in source:
                            count += 1
                            name = safe_relative(item.name)
                            if count > MAX_MEMBERS or item.size < 0:
                                raise EvidenceError('Archive member limit exceeded')
                            if not (item.isdir() or item.isfile()) or item.issparse():
                                raise EvidenceError('Archive links and special files are not permitted')
                            total += item.size
                            if total > MAX_ARCHIVE or item.size > MAX_FILE:
                                raise EvidenceError('Archive member exceeds its size limit')
                            if item.isfile() and name in seen:
                                raise EvidenceError('Duplicate archive member')
                            seen.add(name)
                            if item.isfile() and self.select_dut(name):
                                self.dut[name] = source.extractfile(item).read(MAX_FILE + 1)
            except (tarfile.TarError, OSError, EOFError):
                raise EvidenceError('Invalid DUT evidence archive') from None
        else:
            # The same whitelist is usable with an already extracted artifact.
            base = self.root / 'dut-evidence/results'
            if base.is_symlink():
                raise EvidenceError('Symlinks are not permitted in evidence inputs')
            if base.exists():
                total, count = 0, 0
                for current, dirs, names in os.walk(base, followlinks=False):
                    for child in dirs + names:
                        if (Path(current) / child).is_symlink():
                            raise EvidenceError('Symlinks are not permitted in evidence inputs')
                    for child in names:
                        path = Path(current) / child
                        relative = path.relative_to(self.root / 'dut-evidence').as_posix()
                        count += 1
                        if count > MAX_MEMBERS:
                            raise EvidenceError('Evidence member limit exceeded')
                        if self.select_dut(relative):
                            data = self.read('dut-evidence/' + relative)
                            total += len(data)
                            if total > MAX_ARCHIVE:
                                raise EvidenceError('Expanded evidence exceeds its size limit')
                            self.dut[relative] = data

    def parse_json(self, data):
        if data is None:
            return None
        try:
            value = strict_json.loads(data)
        except ValueError:
            raise EvidenceError('Invalid JSON evidence') from None
        self.secrets.update(redaction.sensitive_values(value))
        return value

    def json(self, relative, dut=False):
        data = self.dut.get('results/' + relative) if dut else self.read(relative)
        value = self.parse_json(data)
        if value is not None and not isinstance(value, dict):
            raise EvidenceError('Expected a JSON object')
        return value or {}

    def text(self, relative, dut=False):
        data = self.dut.get('results/' + relative) if dut else self.read(relative)
        return data.decode('utf-8', 'replace') if data is not None else ''

    def clean(self, value):
        return redaction.clean_text(str(value), self.secrets)




def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def telemetry(text):
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text))
    required = {'timestamp_utc', 'stage', 'kind', 'sensor', 'value', 'unit'}
    if not required.issubset(reader.fieldnames or []):
        raise EvidenceError('Invalid telemetry columns')
    rows = []
    for count, row in enumerate(reader, 1):
        if count > MAX_ROWS:
            raise EvidenceError('Telemetry row limit exceeded')
        try:
            value = float(row['value'])
            stamp = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
            if not math.isfinite(value) or stamp.tzinfo is None:
                raise ValueError()
            rows.append({**row, 'value': value, 'time': stamp.timestamp()})
        except (ValueError, TypeError, AttributeError, OverflowError):
            raise EvidenceError('Invalid telemetry row') from None
    return rows


def failure_excerpt(value):
    # Prepare exceptions may append a raw UART tail. The public report shows
    # the cause; sanitized fault-event metadata supplies individual panic lines.
    value = str(value).split('(last:', 1)[0]
    return value[:700].rstrip()


def measurement_inputs(evidence):
    docs = {name: evidence.json(name) for name in ROOT_JSON}
    stages = {name: evidence.json(name + '.json', True) for name in ('baseline', 'cpu', 'memory', 'storage', 'selftests', 'final-check')}
    histories = [evidence.parse_json(data) for name, data in sorted(evidence.dut.items())
                 if re.fullmatch(r'results/history/final-check-[0-9]+/final-check.json', name)]
    faults = list(docs['probe-evidence.json'].get('faults', []))
    # Preserve exported console-fault diagnostics without deriving test outcomes.
    events_root = evidence.root / 'debug-probe-events'
    if events_root.is_symlink():
        raise EvidenceError('Symlinks are not permitted in evidence inputs')
    if events_root.exists():
        paths = list(events_root.glob('*/events.jsonl'))
        if len(paths) > 32:
            raise EvidenceError('Too many probe event streams')
        for path in paths:
            raw = evidence.read(path.relative_to(evidence.root).as_posix())
            for line in raw.splitlines():
                if not line.strip():
                    continue
                event = evidence.parse_json(line)
                if not isinstance(event, dict):
                    raise EvidenceError('Invalid probe event')
                if event.get('event') == 'fault' and not any(event.get('at') == f.get('at') and event.get('text') == f.get('text') for f in faults):
                    faults.append(event)
    return {'docs': docs, 'stages': stages, 'histories': histories,
            'faults': faults, 'telemetry': telemetry(evidence.text('telemetry.csv', True))}
