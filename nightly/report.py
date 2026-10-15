#!/usr/bin/env python3
"""Render a self-contained qualification report from bounded, local evidence.

This is a presentation layer, not a replacement for the suite or restore gates.
Missing evidence stays missing. Raw UART captures are never read or embedded.
Only Python's standard library is required; archives are streamed, never extracted.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import gzip
import html
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import statistics
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

try:
    from .evidence import scrub_text
except ImportError:
    from evidence import scrub_text


MAX_FILE = 8 * 1024 * 1024
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_MEMBERS = 512
MAX_ROWS = 100_000
PHASES = (
    ('tools-preflight', 'Tools', 'Validate the AArch64 tool bundle and its provenance.', 'Binary SHA256 and kernel revision match.'),
    ('install-candidate', 'Install OS', 'Install the selected bundle through the lab service.', 'Installation verified; BUILD_ID, kernel and profile match.'),
    ('smoke-and-tools', 'Initial checks', 'Identify MCU/Linux, check devices and capture the baseline.', 'Required device checks have no failures or skips; baseline has no gated fault signatures.'),
    ('cpu-stress', 'CPU', 'Exercise all CPUs; the actual command records methods and duration.', 'stress-ng returns RC=0; monitoring detects no error or boot ID change.'),
    ('memory-integrity', 'Memory', 'Check the allocated RAM region with memtester.', 'RC=0; the requested allocation and integrity passes complete.'),
    ('ufs-file-integrity', 'UFS', 'Write a temporary file on confirmed UFS storage and read it back with CRC32C verification.', 'RC=0; the entire requested size is written and verified.'),
    ('ethernet-bidirectional', 'Ethernet', 'Run TCP traffic in each direction, sequentially.', 'Both JSON results are complete and contain traffic; no throughput threshold is configured.'),
    ('kernel-selftests', 'Kernel selftests', 'Run four selected selftests built from the exact kernel revision.', 'RC=0; no failing TAP cases; an all-skipped result does not pass.'),
    ('post-stress-health', 'After stress', 'Recheck identity, devices, dmesg and network counters.', 'Boot ID is unchanged; checks pass; no new gated fault signatures.'),
    ('planned-reboot', 'Reboot', 'Perform one planned reboot and verify the OS again.', 'New boot ID; same candidate; required checks pass.'),
)
SELFTESTS = ('pidfd/pidfd_open_test', 'membarrier/membarrier_test_single_thread',
             'membarrier/membarrier_test_multi_thread', 'rseq/basic_test')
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
STATUS_LABELS = {'passed': 'PASS', 'pass': 'PASS', 'failed': 'FAIL', 'fail': 'FAIL',
                 'error': 'ERROR', 'skipped': 'SKIPPED', 'skip': 'SKIPPED',
                 'not-run': 'NOT RUN', 'running': 'RUNNING', 'incomplete': 'INCOMPLETE'}
SENSITIVE = re.compile(r'password|passwd|token|secret|authorization|credential', re.I)
ASSIGNMENT = re.compile(r'''(?ix)((?:\b[\w-]*(?:password|passwd|token|secret|credential)[\w-]*|\bSSHPASS|\bauthorization)\b["']?\s*(?:[:=]\s*|\s+))(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}]+)''')


class ReportError(ValueError):
    pass


class LimitedReader:
    def __init__(self, stream, limit):
        self.stream, self.remaining = stream, limit

    def read(self, size=-1):
        size = self.remaining + 1 if size < 0 else min(size, self.remaining + 1)
        data = self.stream.read(size)
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ReportError('Archive exceeds the expanded size limit')
        return data


def safe_relative(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name or '\x00' in name:
        raise ReportError('Unsafe evidence path')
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
    def __init__(self, root):
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise ReportError('Results must be an existing real directory')
        self.root = root.resolve()
        self.secrets = set()
        self.dut = {}
        self.load_dut()

    def read(self, relative, limit=MAX_FILE):
        relative = safe_relative(relative)
        path = self.root
        for part in PurePosixPath(relative).parts:
            path = path / part
            if path.is_symlink():
                raise ReportError('Symlinks are not permitted in evidence inputs')
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > limit:
            raise ReportError('Evidence file exceeds its size limit or is not regular')
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
                data = stream.read(limit + 1)
        except OSError:
            raise ReportError('Cannot read evidence file') from None
        if len(data) > limit:
            raise ReportError('Evidence file exceeds its size limit')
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
                                raise ReportError('Archive member limit exceeded')
                            if not (item.isdir() or item.isfile()) or item.issparse():
                                raise ReportError('Archive links and special files are not permitted')
                            total += item.size
                            if total > MAX_ARCHIVE or item.size > MAX_FILE:
                                raise ReportError('Archive member exceeds its size limit')
                            if item.isfile() and name in seen:
                                raise ReportError('Duplicate archive member')
                            seen.add(name)
                            if item.isfile() and selected_dut(name):
                                self.dut[name] = source.extractfile(item).read(MAX_FILE + 1)
            except (tarfile.TarError, OSError, EOFError):
                raise ReportError('Invalid DUT evidence archive') from None
        else:
            # The same whitelist is usable with an already extracted artifact.
            base = self.root / 'dut-evidence/results'
            if base.is_symlink():
                raise ReportError('Symlinks are not permitted in evidence inputs')
            if base.exists():
                total, count = 0, 0
                for current, dirs, names in os.walk(base, followlinks=False):
                    for child in dirs + names:
                        if (Path(current) / child).is_symlink():
                            raise ReportError('Symlinks are not permitted in evidence inputs')
                    for child in names:
                        path = Path(current) / child
                        relative = path.relative_to(self.root / 'dut-evidence').as_posix()
                        count += 1
                        if count > MAX_MEMBERS:
                            raise ReportError('Evidence member limit exceeded')
                        if selected_dut(relative):
                            data = self.read('dut-evidence/' + relative)
                            total += len(data)
                            if total > MAX_ARCHIVE:
                                raise ReportError('Expanded evidence exceeds its size limit')
                            self.dut[relative] = data

    def remember_secrets(self, value):
        if isinstance(value, dict):
            for key, item in value.items():
                if SENSITIVE.search(key) and isinstance(item, str) and item and item != '[redacted]':
                    self.secrets.add(item)
                else:
                    self.remember_secrets(item)
        elif isinstance(value, list):
            for item in value:
                self.remember_secrets(item)

    def parse_json(self, data):
        if data is None:
            return None
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ReportError('Duplicate JSON key in evidence')
                result[key] = value
            return result
        def invalid(_):
            raise ReportError('Non-finite JSON value')
        def finite_float(text):
            value = float(text)
            if not math.isfinite(value):
                invalid(text)
            return value
        try:
            value = json.loads(data, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite_float)
        except (ValueError, UnicodeError, RecursionError):
            raise ReportError('Invalid JSON evidence') from None
        self.remember_secrets(value)
        return value

    def json(self, relative, dut=False):
        data = self.dut.get('results/' + relative) if dut else self.read(relative)
        value = self.parse_json(data)
        if value is not None and not isinstance(value, dict):
            raise ReportError('Expected a JSON object')
        return value or {}

    def text(self, relative, dut=False):
        data = self.dut.get('results/' + relative) if dut else self.read(relative)
        return data.decode('utf-8', 'replace') if data is not None else ''

    def clean(self, value):
        text = scrub_text(str(value), self.secrets)
        text = re.sub(r'(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+', r'\1[redacted]', text)
        text = re.sub(r'''(?i)(\bsshpass\s+-p\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)''', r'\1[redacted]', text)
        text = ASSIGNMENT.sub(r'\1[redacted]', text)
        text = re.sub(r'(?i)(https?://)[^/@\s]+:[^/@\s]+@', r'\1[redacted]@', text)
        return text

    def e(self, value):
        return html.escape(self.clean(value), quote=True)


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def fmt(value, digits=1):
    return f'{value:,.{digits}f}'.replace(',', ' ') if number(value) else '—'


def duration(value):
    if not number(value):
        return '—'
    return f'{int(value // 60)}:{value % 60:04.1f}' if value >= 60 else f'{value:.2f} s'


def utc(value):
    try:
        moment = (datetime.fromtimestamp(value, timezone.utc) if number(value)
                  else datetime.fromisoformat(value.replace('Z', '+00:00')))
        return moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    except (AttributeError, ValueError, OverflowError, OSError, TypeError):
        return 'Time not recorded'


def terminal_text(text):
    out = []
    for char in text:
        if char == '\b':
            if out and out[-1] != '\n':
                out.pop()
        elif char == '\r':
            while out and out[-1] != '\n':
                out.pop()
        else:
            out.append(char)
    return ''.join(out)


def junit(data):
    if data is None:
        return {'status': 'not-run', 'cases': 0, 'passed': 0, 'failed': 0, 'skipped': 0}
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ReportError('DTD/entity declarations are not permitted in JUnit')
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ReportError('Invalid JUnit evidence') from None
    cases = list(root.iter('testcase'))
    failed = sum(c.find('failure') is not None or c.find('error') is not None for c in cases)
    skipped = sum(c.find('skipped') is not None for c in cases)
    return {'status': 'failed' if failed else 'skipped' if skipped else 'passed' if cases else 'not-run',
            'cases': len(cases), 'passed': len(cases) - failed - skipped, 'failed': failed, 'skipped': skipped}


def telemetry(text):
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text))
    required = {'timestamp_utc', 'stage', 'kind', 'sensor', 'value', 'unit'}
    if not required.issubset(reader.fieldnames or []):
        raise ReportError('Invalid telemetry columns')
    rows = []
    for count, row in enumerate(reader, 1):
        if count > MAX_ROWS:
            raise ReportError('Telemetry row limit exceeded')
        try:
            value = float(row['value'])
            stamp = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
            if not math.isfinite(value) or stamp.tzinfo is None:
                raise ValueError()
            rows.append({**row, 'value': value, 'time': stamp.timestamp()})
        except (ValueError, TypeError, AttributeError, OverflowError):
            raise ReportError('Invalid telemetry row') from None
    return rows


def badge(status, e):
    normalized = status if status in STATUS_LABELS else 'incomplete'
    css = 'good' if normalized in ('passed', 'pass') else 'bad' if normalized in ('failed', 'fail', 'error') else 'neutral'
    return f'<span class="badge {css}">{e(STATUS_LABELS[normalized])}</span>'


def selftest_status(test):
    if not test:
        return 'not-run'
    tap = test.get('tap', {})
    if test.get('returncode') == 4 or (tap.get('cases') and tap.get('skipped') == tap.get('cases')):
        return 'skipped'
    if test.get('returncode') != 0 or tap.get('failed'):
        return 'failed'
    return 'passed'


def failure_excerpt(value):
    # Prepare exceptions may append a raw UART tail. The public report shows
    # the cause; sanitized fault-event metadata supplies individual panic lines.
    value = str(value).split('(last:', 1)[0]
    return value[:700].rstrip()


def safe_link(url, label, e):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.netloc or parsed.username
                or parsed.query or SENSITIVE.search(parsed.fragment)):
            return e(label)
    except (ValueError, TypeError):
        return e(label)
    return f'<a href="{e(url)}" rel="noreferrer noopener">{e(label)} ↗</a>'


def graph(rows, e):
    rows = [r for r in rows if r['kind'] == 'temperature' and r['unit'] == 'mC']
    if not rows:
        return '<p class="empty">No telemetry received. Missing evidence is not treated as a pass.</p>'
    names = sorted({r['sensor'] for r in rows})
    selected = [next((n for n in names if key in n), None) for key in ('bigcore', 'littlecore', 'package')]
    selected = list(dict.fromkeys(n for n in selected if n)) or names[:3]
    plotted = [r for r in rows if r['sensor'] in selected]
    start, end = min(r['time'] for r in plotted), max(r['time'] for r in plotted)
    low = math.floor(min(r['value'] for r in plotted) / 10_000) * 10
    high = math.ceil(max(r['value'] for r in plotted) / 10_000) * 10
    if high <= low:
        high = low + 10
    colors = ('#e36b45', '#a74478', '#237f9d')
    x = lambda stamp: 58 + (stamp - start) / max(1, end - start) * 854
    y = lambda value: 225 - (value / 1000 - low) / (high - low) * 185
    parts = ['<svg class="chart" viewBox="0 0 960 270" role="img" aria-label="Temperature over time">',
             '<title>Sensor temperature over time, °C. Gaps longer than 30 s are not connected.</title>']
    for index in range(5):
        temp = low + (high - low) * index / 4
        yy = y(temp * 1000)
        parts.append(f'<path d="M58 {yy:.1f}H912" class="grid"/><text x="44" y="{yy + 4:.1f}" text-anchor="end">{temp:g}°</text>')
        seconds = (end - start) * index / 4
        parts.append(f'<text x="{58 + 854 * index / 4:.1f}" y="252" text-anchor="middle">{seconds / 60:.1f} min</text>')
    legend = []
    for name, color in zip(selected, colors):
        values = sorted((r for r in plotted if r['sensor'] == name), key=lambda r: r['time'])
        # A long report remains bounded without dropping local temperature peaks.
        if len(values) > 3000:
            size = math.ceil(len(values) / 1500)
            buckets = [values[i:i + size] for i in range(0, len(values), size)]
            values = sorted([v for b in buckets for v in (min(b, key=lambda r: r['value']), max(b, key=lambda r: r['value']))], key=lambda r: r['time'])
        segments, current = [], []
        for row in values:
            if current and row['time'] - current[-1]['time'] > 30:
                segments.append(current)
                current = []
            current.append(row)
        segments.append(current)
        for segment in segments:
            points = ' '.join(f'{x(r["time"]):.1f},{y(r["value"]):.1f}' for r in segment)
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.2" points="{points}"/>')
        legend.append(f'<span><i style="background:{color}"></i>{e(name.split(":")[-1])}</span>')
    return ''.join(parts) + '</svg><div class="legend">' + ''.join(legend) + '</div>'


def load_model(evidence):
    docs = {name: evidence.json(name) for name in ROOT_JSON}
    stages = {name: evidence.json(name + '.json', True) for name in ('baseline', 'cpu', 'memory', 'storage', 'selftests', 'final-check')}
    histories = [evidence.parse_json(data) for name, data in sorted(evidence.dut.items())
                 if re.fullmatch(r'results/history/final-check-[0-9]+/final-check.json', name)]
    devices = {name: junit(evidence.read(name + '-devices.xml')) for name in ('before', 'after-stress', 'after-reboot')}
    faults = list(docs['probe-evidence.json'].get('faults', []))
    # Older failed runs exported fault events but did not index them in the manifest.
    events_root = evidence.root / 'debug-probe-events'
    if events_root.is_symlink():
        raise ReportError('Symlinks are not permitted in evidence inputs')
    if events_root.exists():
        paths = list(events_root.glob('*/events.jsonl'))
        if len(paths) > 32:
            raise ReportError('Too many probe event streams')
        for path in paths:
            raw = evidence.read(path.relative_to(evidence.root).as_posix())
            for line in raw.splitlines():
                if not line.strip():
                    continue
                event = evidence.parse_json(line)
                if not isinstance(event, dict):
                    raise ReportError('Invalid probe event')
                if event.get('event') == 'fault' and not any(event.get('at') == f.get('at') and event.get('text') == f.get('text') for f in faults):
                    faults.append(event)
    summary = docs['summary.json']
    phases = summary.get('phases', [])
    if not isinstance(phases, list) or any(not isinstance(p, dict) for p in phases):
        raise ReportError('Invalid phase list')
    if len({p.get('name') for p in phases}) != len(phases):
        raise ReportError('Duplicate phase result')
    phase_map = {p.get('name'): p for p in phases}
    workflow = docs['workflow-status.json'] or docs['run-origin.json']
    workflow_status = workflow.get('status', workflow.get('conclusion', workflow.get('outcome', 'incomplete')))
    reported = summary.get('status', workflow_status)
    failed = reported in ('failed', 'failure', 'cancelled', 'timed_out') or bool(faults)
    failed |= workflow_status in ('failed', 'failure', 'cancelled', 'timed_out')
    failed |= any(p.get('status') in ('failed', 'error') for p in phases)
    failed |= any(v.get('status') in ('failed', 'fail', 'error', 'timeout') for v in stages.values())
    failed |= any(v['failed'] for v in devices.values())
    tests = {t.get('test'): t for t in stages['selftests'].get('tests', [])}
    failed |= any(selftest_status(t) == 'failed' for t in tests.values())
    failed |= any(docs['iperf-' + direction + '.json'].get('error') for direction in ('forward', 'reverse'))
    complete = reported == 'passed' and all(phase_map.get(name, {}).get('status') == 'passed' for name, *_ in PHASES)
    complete &= all(stages[name].get('status') == 'pass' for name in stages)
    complete &= all(v['status'] == 'passed' for v in devices.values())
    complete &= all(selftest_status(tests.get(name)) == 'passed' for name in SELFTESTS)
    complete &= all(bool(docs['iperf-' + direction + '.json'].get('end')) for direction in ('forward', 'reverse'))
    status = 'failed' if failed else 'passed' if complete else 'incomplete'
    return {'docs': docs, 'stages': stages, 'histories': histories, 'devices': devices,
            'faults': faults, 'phases': phase_map, 'status': status,
            'telemetry': telemetry(evidence.text('telemetry.csv', True))}


CSS = '''
:root{--ink:#182b39;--muted:#60717b;--line:#dce4e5;--paper:#f4f6f3;--green:#146c51;--red:#a33437;--amber:#8a5720}*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}main{max-width:1180px;margin:auto;padding:42px 32px 64px}a{color:#176b83;text-decoration:none}a:hover{text-decoration:underline}.mast{display:flex;justify-content:space-between;gap:18px;align-items:center;margin-bottom:26px}.brand{font-weight:750;letter-spacing:.13em;font-size:12px}.eyebrow{font-size:11px;text-transform:uppercase;letter-spacing:.13em;color:var(--muted);font-weight:700}.hero{background:#18333e;color:#fff;border-radius:20px;padding:34px 38px;position:relative;overflow:hidden}.hero:after{content:"";position:absolute;right:-70px;top:-120px;width:370px;height:370px;border:1px solid #ffffff18;border-radius:50%;pointer-events:none}.hero h1{font-size:38px;line-height:1.15;margin:10px 0 14px;letter-spacing:-.04em}.hero p{max-width:760px;color:#d4e1e4;margin:8px 0}.hero .eyebrow{color:#afc8cd}.hero .badge{margin-left:12px;vertical-align:middle}.hero-meta{display:flex;gap:28px;flex-wrap:wrap;margin-top:26px;font-size:13px;color:#d4e1e4}.restore{margin:18px 0 26px;padding:13px 18px;background:#fff3dc;border:1px solid #efdbb5;border-radius:10px;color:#765223;font-size:13px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:24px 0}.stat{background:#fff;padding:19px 22px;border:1px solid var(--line);border-radius:12px}.stat strong{display:block;font-size:29px;letter-spacing:-.03em;margin:3px 0}.stat small{color:var(--muted)}section{margin-top:30px;background:#fff;border:1px solid var(--line);border-radius:16px;padding:26px 28px}h2{margin:0 0 6px;font-size:21px;letter-spacing:-.02em}h3{font-size:15px;margin:20px 0 8px}.section-head{display:flex;align-items:baseline;justify-content:space-between;gap:14px;margin-bottom:18px}.subtle,.empty{color:var(--muted);font-size:13px}.empty{padding:18px;background:#f6f8f8;border-radius:8px}table{width:100%;border-collapse:collapse;font-size:13px}th{text-align:left;color:var(--muted);font-weight:600;font-size:11px;letter-spacing:.04em;text-transform:uppercase}td,th{padding:12px 10px;border-bottom:1px solid #e6ebeb;vertical-align:top}td:first-child,th:first-child{padding-left:0}tr:last-child td{border-bottom:0}.badge{display:inline-block;font-size:10px;font-weight:800;letter-spacing:.055em;border-radius:5px;padding:4px 7px;white-space:nowrap}.good{background:#dcf2e7;color:var(--green)}.bad{background:#fde2e2;color:var(--red)}.neutral{background:#e9eef0;color:#526873}.warn{background:#fff3dc;color:var(--amber)}.phase-name{font-weight:700;white-space:nowrap}.phase-note{color:var(--muted);font-size:12px;margin-top:5px}.criteria{max-width:330px}details{margin-top:8px}summary{cursor:pointer;color:#176b83;font-size:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f6f6;border:1px solid #e1e9e9;border-radius:8px;padding:12px;font:11px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;max-height:260px;overflow:auto}code{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;overflow-wrap:anywhere}.findings{display:grid;grid-template-columns:1fr 1fr;gap:20px}.finding{padding:14px 16px;border-radius:9px;background:#f6f8f8;border-left:3px solid #e1ae57;margin:10px 0;font-size:13px}.finding.failure{border-color:#b34849;background:#fff3f3}.finding b{display:block;margin-bottom:4px}.chart{display:block;width:100%;height:auto;margin-top:12px}.chart text{font:11px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;fill:#71808a}.grid{stroke:#e3e9e9;stroke-width:1}.legend{display:flex;justify-content:center;flex-wrap:wrap;gap:20px;font-size:12px;color:var(--muted)}.legend i{display:inline-block;width:18px;height:3px;margin:0 7px 3px 0}.version-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}.version-grid div{border-bottom:1px solid var(--line);padding-bottom:13px}.version-grid strong{display:block;font-size:14px;margin:4px 0}footer{color:var(--muted);font-size:11px;margin-top:24px;display:flex;justify-content:space-between;gap:20px}.table-scroll{overflow-x:auto}.status-line{font-size:12px;color:var(--muted)}@media(max-width:760px){main{padding:20px 14px}.hero{padding:26px 22px}.hero h1{font-size:30px}.stats{grid-template-columns:1fr 1fr}.findings,.version-grid{grid-template-columns:1fr}section{padding:20px 18px}.hero-meta{gap:14px}.mast{align-items:flex-start}.criteria{min-width:230px}.phase-name{white-space:normal}}@media print{body{background:white}main{max-width:none;padding:0}.hero,section,.stat{break-inside:avoid}details{display:block}pre{max-height:none}.hero{print-color-adjust:exact}.stats{grid-template-columns:repeat(4,1fr)}a{color:inherit}section{margin-top:18px}}
'''
CSS += '''
.hero a{color:#a5dce5}.findings{display:block}.findings>div:last-child{display:grid;grid-template-columns:1fr 1fr;gap:10px 18px}.findings>div:last-child>h3{grid-column:1/-1}.findings>div:last-child>.finding{margin:0}.findings>div:first-child>.finding{white-space:pre-wrap}
@media(max-width:760px){.findings>div:last-child{grid-template-columns:1fr}.section-head{display:block}.section-head>.subtle{display:block;margin-top:5px}}
'''


def render(results):
    evidence = Evidence(results)
    model = load_model(evidence)
    e = evidence.e
    docs, stages, rows = model['docs'], model['stages'], model['telemetry']
    summary, provenance = docs['summary.json'], docs['provenance.json']
    origin, workflow = docs['run-origin.json'], docs['workflow-status.json']
    expected = docs['candidate.json'].get('linux', {}).get('expect', {})
    run_id = summary.get('github_run_id') or origin.get('run_id') or workflow.get('run_id') or 'not recorded'
    run_url = workflow.get('url') or origin.get('url')
    elapsed = (summary.get('finished_at', 0) - summary.get('started_at', 0)
               if number(summary.get('finished_at')) and number(summary.get('started_at')) else None)
    devices = model['devices']
    device_pass = sum(d['passed'] for d in devices.values())
    device_total = sum(d['cases'] for d in devices.values())
    temperatures = [r['value'] / 1000 for r in rows if r['kind'] == 'temperature' and r['unit'] == 'mC']
    peak = max(temperatures) if temperatures else None
    passed_phases = sum(model['phases'].get(name, {}).get('status') == 'passed' for name, *_ in PHASES)
    status_text = {'passed': 'Passed the selected criteria', 'failed': 'The run failed',
                   'incomplete': 'Evidence is incomplete'}[model['status']]
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
             '<title>Flipper One · Linux qualification</title><style>', CSS, '</style></head><body><main>',
             '<div class="mast"><div class="brand">FLIPPER ONE / LAB</div><div class="status-line">Self-contained report · no external resources</div></div>',
             '<header class="hero"><div class="eyebrow">Linux qualification</div>',
             f'<h1>{e(status_text)} {badge(model["status"], e)}</h1>',
             '<p>Measured results from the selected test suite. PASS applies to its defined criteria; diagnostic findings and coverage limits are listed separately.</p>',
             f'<div class="hero-meta"><span>Run {e(run_id)}</span><span>{e(utc(summary.get("started_at") or origin.get("created_at")))}</span>',
             f'<span>Suite time: {e(duration(elapsed))}</span><span>{safe_link(run_url, "GitHub Actions", e) if run_url else ""}</span></div></header>',
             '<div class="restore"><strong>Lab restoration: awaiting external confirmation.</strong> This report does not confirm baseline restoration or DUT release; cleanup runs after the job.</div>',
             '<div class="stats">',
             f'<div class="stat"><div class="eyebrow">Phases</div><strong>{passed_phases}/{len(PHASES)}</strong><small>required phases passed</small></div>',
             f'<div class="stat"><div class="eyebrow">Devices</div><strong>{device_pass}/{device_total if device_total else "—"}</strong><small>initialization checks, three checkpoints</small></div>',
             f'<div class="stat"><div class="eyebrow">Peak temperature</div><strong>{fmt(peak, 1)} °C</strong><small>diagnostic telemetry</small></div>',
             f'<div class="stat"><div class="eyebrow">Console faults</div><strong>{len(model["faults"]) if docs["probe-evidence.json"] else "—"}</strong><small>{"from exported events" if docs["probe-evidence.json"] else "evidence unavailable"}</small></div></div>']
    failures = [(p.get('name', 'Phase'), p.get('error', 'Phase failed')) for p in model['phases'].values() if p.get('status') in ('failed', 'error')]
    failures += [('Console fault', f.get('text', 'Fault detected')) for f in model['faults']]
    if workflow.get('error'):
        failures.append(('Workflow', workflow['error']))
    if workflow.get('status') in ('failure', 'failed', 'cancelled', 'timed_out'):
        steps = workflow.get('steps', {})
        failed_steps = ', '.join(str(k) for k, v in steps.items() if v in ('failure', 'failed', 'cancelled'))
        failures.append(('Workflow: ' + workflow['status'], 'Failed steps: ' + failed_steps if failed_steps else 'The workflow did not complete successfully.'))
    if not summary:
        failures.append(('Missing summary', 'The suite may not have started or finished recording its result. Missing phases are marked NOT RUN.'))
    elif summary.get('status') == 'passed' and model['status'] != 'passed':
        failures.append(('PASS is not fully supported', 'The summary reports PASS, but required evidence is missing, skipped or contains errors.'))
    diagnostics = []
    baseline_text = evidence.text('baseline-dmesg.log', True)
    before_reboot = model['histories'][-1] if model['histories'] else stages['final-check']
    delta_text = next((data.decode('utf-8', 'replace') for name, data in sorted(evidence.dut.items(), reverse=True)
                       if re.fullmatch(r'results/history/final-check-[0-9]+/new-dmesg.log', name)), evidence.text('new-dmesg.log', True))
    post_text = evidence.text('final-dmesg.log', True)
    if baseline_text or delta_text:
        recoveries = (baseline_text.count('SDA held low'), delta_text.count('SDA held low'))
        if any(recoveries):
            diagnostics.append(('I²C bus recovery', f'SDA held low: baseline {recoveries[0]}, post-stress delta {recoveries[1]}. This message does not identify which device held the shared bus low.'))
    patterns = (('Kernel WARN', r'\bWARNING:'), ('HDMI / ASoC', r'ASoC error'),
                ('Bluetooth timeout', r'Opcode .*failed: -110'), ('UCSI', r'Failed to register UCSI'),
                ('USB reset', r'reset (?:SuperSpeed|high-speed|full-speed) USB device'))
    for title, pattern in patterns:
        baseline_count, after_count = len(re.findall(pattern, baseline_text)), len(re.findall(pattern, post_text))
        if baseline_count or after_count:
            diagnostics.append((title, f'Messages in baseline: {baseline_count}; in the latest full boot log: {after_count}. Separate from the gated fault signatures.'))
    counters = before_reboot.get('network_counters', {})
    dropped = sum(v or 0 for values in (counters.get('delta') or {}).values() for k, v in values.items() if k.endswith('_dropped') and number(v))
    retrans = {direction: docs['iperf-' + direction + '.json'].get('end', {}).get('sum_sent', {}).get('retransmits') for direction in ('forward', 'reverse')}
    if dropped or any(v for v in retrans.values() if number(v)):
        diagnostics.append(('Network drops and retransmits', f'Dropped counter delta across interfaces: {dropped}; TCP retransmits forward/reverse: {fmt(retrans["forward"], 0)} / {fmt(retrans["reverse"], 0)}. The suite does not apply a link-quality threshold.'))
    skipped = sum(v['skipped'] for v in devices.values()) + sum(t.get('tap', {}).get('skipped', 0) for t in stages['selftests'].get('tests', []))
    if skipped:
        diagnostics.append(('Skipped checks', f'SKIP in available JUnit/TAP results: {skipped}. These are not counted as passed checks.'))
    parts.append('<section><div class="section-head"><h2>Findings</h2><span class="subtle">Failures and diagnostics are separate</span></div><div class="findings"><div><h3>Test result</h3>')
    if failures:
        parts += [f'<div class="finding failure"><b>{e(title)}</b><div>{e(failure_excerpt(text))}</div></div>' for title, text in failures]
    else:
        parts.append('<p class="subtle">No failures were recorded in the required results received.</p>' if model['status'] == 'passed' else '<p class="empty">A complete result is not yet confirmed.</p>')
    parts.append('</div><div><h3>Diagnostic observations</h3>')
    parts += [f'<div class="finding"><b>{e(title)}</b>{e(text)}</div>' for title, text in diagnostics] or ['<p class="subtle">No observations found in the available evidence. Missing logs remain a coverage gap.</p>']
    parts.append('</div></div></section><section><div class="section-head"><h2>Build under test</h2><span class="subtle">Versions from provenance and candidate</span></div><div class="version-grid">')
    versions = [('OS / profile', f'{expected.get("BUILD_ID", "—")} / {expected.get("profile", "—")}'),
                ('Kernel', expected.get('kernel') or provenance.get('kernel', {}).get('release', '—')),
                ('Kernel SHA', provenance.get('kernel', {}).get('revision', '—')),
                ('Bundle SHA256', docs['candidate.json'].get('linux', {}).get('sha256', '—'))]
    if summary.get('workload_profile'):
        versions.append(('Workload profile', summary['workload_profile']))
    if summary.get('budgets', {}).get('controller_seconds'):
        versions.append(('Suite time budget', duration(summary['budgets']['controller_seconds'])))
    if stages['baseline'].get('device_tree_model'):
        versions.append(('Board', stages['baseline']['device_tree_model']))
    for title, value in versions:
        parts.append(f'<div><span class="eyebrow">{e(title)}</span><strong><code>{e(value)}</code></strong></div>')
    for name in ('bundle', 'rootfs', 'kernel'):
        build = provenance.get(name, {}).get('build', {})
        if build:
            parts.append(f'<div><span class="eyebrow">{e(name)}</span><strong>{safe_link(build.get("url"), str(build.get("builder", name)) + " #" + str(build.get("number", "—")), e)}</strong></div>')
    tool_versions = ', '.join(str(t.get('name', '?')) + ' ' + str(t.get('version', '?')) for t in docs['tools-manifest.json'].get('tools', []))
    if tool_versions:
        parts.append(f'<div><span class="eyebrow">Utilities</span><strong>{e(tool_versions)}</strong></div>')
    parts.append('</div></section><section><div class="section-head"><h2>Phases and pass criteria</h2><span class="subtle">Durations come from recorded results</span></div>')
    parameters = summary.get('workload_parameters', {})
    if parameters:
        cpu, memory, storage, network = (parameters.get(name, {}) for name in ('cpu', 'memory', 'storage', 'network'))
        plan = (f'Configured profile: CPU {duration(cpu.get("seconds"))}; '
                f'RAM: VM {fmt(memory.get("vm_total_mib"), 0)} MiB / {duration(memory.get("vm_seconds"))}, '
                f'memtester {fmt(memory.get("memtester_mib"), 0)} MiB × {fmt(memory.get("memtester_iterations"), 0)}; '
                f'UFS {fmt(storage.get("size_mib"), 0)} MiB; Ethernet {duration(network.get("seconds_per_direction"))} per direction. '
                'These are requested parameters; actual results follow below.')
        parts.append(f'<p class="subtle">{e(plan)}</p>')
    parts.append('<div class="table-scroll"><table><thead><tr><th>Phase</th><th>Result</th><th>Time</th><th>What was tested / pass criteria</th></tr></thead><tbody>')
    phase_stage = {'cpu-stress': 'cpu', 'memory-integrity': 'memory', 'ufs-file-integrity': 'storage', 'kernel-selftests': 'selftests'}
    command_logs = {'install-candidate': ('initial-state.log', 'upload.log', 'prepare.log'),
                    'tools-preflight': ('tools-checksums.log',),
                    'smoke-and-tools': ('mcu-identity.log', 'before.log', 'before-labgrid.log', 'dut-baseline.log'),
                    'post-stress-health': ('after-stress.log', 'after-stress-labgrid.log', 'dut-final-check.log'),
                    'ethernet-bidirectional': ('iperf-forward.log', 'iperf-reverse.log'), 'planned-reboot': ('request-reboot.log',)}
    for name, title, description, criterion in PHASES:
        phase = model['phases'].get(name, {})
        commands = []
        stage = stages.get(phase_stage.get(name), {})
        if stage.get('vm_stress', {}).get('argv'):
            commands.append(shlex.join(str(arg) for arg in stage['vm_stress']['argv']))
            description = 'Exercise RAM with stress-ng VM, then complete a memtester pass on the allocated region.'
        if stage.get('argv'):
            commands.append(shlex.join(str(arg) for arg in stage['argv']))
        if stage.get('command', {}).get('argv'):
            commands.append(shlex.join(str(arg) for arg in stage['command']['argv']))
        commands.extend(shlex.join(str(a) for a in t.get('argv', [])) for t in stage.get('tests', []))
        for log in command_logs.get(name, ()):
            commands.extend(line[len('COMMAND '):] for line in evidence.text(log).splitlines() if line.startswith('COMMAND '))
        details = '<details><summary>Actual commands</summary><pre>' + e('\n'.join(commands)) + '</pre></details>' if commands else ''
        parts.append(f'<tr><td class="phase-name">{e(title)}</td><td>{badge(phase.get("status", "not-run"), e)}</td><td>{e(duration(phase.get("seconds")))}</td><td class="criteria">{e(description)}<div class="phase-note">{e(criterion)}</div>{details}</td></tr>')
    parts.append('</tbody></table></div></section>')
    metrics = []
    cpu_log = evidence.text('cpu.log', True)
    match = re.search(r'stress-ng: metrc:.*?\bcpu\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)', cpu_log)
    if stages['cpu']:
        metrics.append(('CPU', badge(stages['cpu'].get('status'), e), e(f'{duration(stages["cpu"].get("duration_seconds"))}; ' + (f'{match[1]} bogo ops; {match[5]} ops/s (wall)' if match else 'bogo metrics were not found in the log'))))
    memory_log = terminal_text(evidence.text('memory.log', True))
    memory_cases = re.findall(r'^\s*([^\n:]+):\s*ok\s*$', memory_log, re.M)
    if stages['memory']:
        vm = stages['memory'].get('vm_stress') or evidence.json('memory-stress.json', True)
        if vm:
            metrics.append(('RAM / VM stress', badge('passed' if vm.get('returncode') == 0 else 'failed', e),
                            e(f'{duration(vm.get("duration_seconds"))}; ' + shlex.join(str(a) for a in vm.get('argv', [])))))
        args = stages['memory'].get('argv', [])
        metrics.append(('RAM / memtester', badge(stages['memory'].get('status'), e), e(f'{" ".join(str(a) for a in args[1:]) or "allocation not recorded"}; {len(memory_cases)} checks ok; whole RAM phase: {duration(stages["memory"].get("duration_seconds"))}; mlock: {"locked" if "...locked." in memory_log else "not confirmed"}')))
    storage = stages['storage']
    if storage:
        verification = storage.get('verification', {})
        fio = evidence.json('storage-fio.json', True)
        jobs = fio.get('jobs', [])
        job = jobs[0] if jobs else verification.get('job', {})
        write_bw, read_bw = job.get('write', {}).get('bw_bytes'), job.get('read', {}).get('bw_bytes')
        metrics.append(('UFS / CRC32C', badge(storage.get('status'), e), e(f'Written {fmt(verification.get("written_bytes"), 0)} B; verified {fmt(verification.get("verified_bytes"), 0)} B. Write {fmt(write_bw / 1048576 if number(write_bw) else None, 2)} MiB/s; read-verify {fmt(read_bw / 1048576 if number(read_bw) else None, 2)} MiB/s.')))
    for direction, label in (('forward', 'VM → DUT'), ('reverse', 'DUT → VM')):
        data = docs['iperf-' + direction + '.json']
        if data:
            received = data.get('end', {}).get('sum_received', {})
            bps = received.get('bits_per_second')
            metrics.append(('Ethernet ' + label, badge('failed' if data.get('error') else 'passed' if received else 'incomplete', e), e(f'{fmt(bps / 1e6 if number(bps) else None, 2)} Mbit/s received; {duration(received.get("seconds"))}; {data.get("start", {}).get("test_start", {}).get("num_streams", "—")} TCP streams; retransmits {fmt(retrans[direction], 0)}.')))
    parts.append('<section><div class="section-head"><h2>Measured results</h2><span class="subtle">No implied performance thresholds</span></div>')
    if metrics:
        parts.append('<div class="table-scroll"><table><thead><tr><th>Workload</th><th>Status</th><th>Measurement</th></tr></thead><tbody>')
        parts += [f'<tr><td class="phase-name">{e(name)}</td><td>{status}</td><td>{text}</td></tr>' for name, status, text in metrics]
        parts.append('</tbody></table></div>')
    else:
        parts.append('<p class="empty">No workload measurements received.</p>')
    parts.append('<p class="subtle">Bogo ops depend on the stress-ng version and methods. The file test does not cover the whole UFS device or power-loss durability; memtester checks only its allocated RAM region.</p></section>')
    parts.append('<section><div class="section-head"><h2>Temperature and CPU frequency</h2><span class="subtle">Elapsed time from the first sample</span></div>')
    parts.append(graph(rows, e))
    cpu_rows = [r for r in rows if r['stage'] == 'cpu' and r['kind'] == 'cpu_frequency' and r['unit'] == 'kHz']
    if cpu_rows:
        parts.append('<div class="table-scroll"><table><thead><tr><th>CPU policy</th><th>Min / median / max</th><th>Samples</th></tr></thead><tbody>')
        for name in sorted({r['sensor'] for r in cpu_rows}):
            values = [r['value'] / 1e6 for r in cpu_rows if r['sensor'] == name]
            parts.append(f'<tr><td>{e(name)}</td><td>{min(values):.3f} / {statistics.median(values):.3f} / {max(values):.3f} GHz</td><td>{len(values)}</td></tr>')
        parts.append('</tbody></table></div>')
    parts.append('<p class="subtle">Temperature and frequency are diagnostic measurements, including workload start and stop transitions. The kernel thermal policy remains active; this chart does not establish a PASS/FAIL threshold.</p></section>')
    parts.append('<section><div class="section-head"><h2>Kernel and devices</h2><span class="subtle">Skipped does not mean passed</span></div><div class="table-scroll"><table><thead><tr><th>Selftest</th><th>Status</th><th>TAP cases / skipped / failed</th></tr></thead><tbody>')
    tests = {t.get('test'): t for t in stages['selftests'].get('tests', [])}
    for name in SELFTESTS:
        test = tests.get(name, {})
        tap = test.get('tap', {})
        state = selftest_status(test)
        detail = 'No TAP output; RC=' + str(test.get('returncode')) if test and not tap.get('cases') else f'{tap.get("cases", "—")} / {tap.get("skipped", "—")} / {tap.get("failed", "—")}'
        parts.append(f'<tr><td><code>{e(name)}</code></td><td>{badge(state, e)}</td><td>{e(detail)}</td></tr>')
    parts.append('</tbody></table></div><h3>Device initialization</h3><div class="table-scroll"><table><thead><tr><th>Checkpoint</th><th>Status</th><th>Passed / total</th><th>Skipped / failed</th></tr></thead><tbody>')
    for name, label in (('before', 'Before stress'), ('after-stress', 'After stress'), ('after-reboot', 'After reboot')):
        dev = devices[name]
        parts.append(f'<tr><td>{label}</td><td>{badge(dev["status"], e)}</td><td>{dev["passed"]} / {dev["cases"]}</td><td>{dev["skipped"]} / {dev["failed"]}</td></tr>')
    parts.append('</tbody></table></div><p class="subtle">These are repeated initialization checks. They do not replace functional audio playback, Wi-Fi/Bluetooth, display or second-Ethernet-port tests.</p></section>')
    parts.append('<section><div class="section-head"><h2>Boot ID and kernel log</h2><span class="subtle">The planned reboot is tracked separately</span></div><div class="table-scroll"><table><thead><tr><th>Checkpoint</th><th>Boot ID</th><th>Scope / lines / fault signatures</th></tr></thead><tbody>')
    for label, data in [('Baseline', stages['baseline']), ('Before reboot', before_reboot), ('Latest check', stages['final-check'])]:
        if data:
            event_count = len(data.get('new_kernel_events', data.get('existing_kernel_events', [])))
            parts.append(f'<tr><td>{label}</td><td><code>{e(data.get("boot_id", "—"))}</code></td><td>{e(data.get("dmesg_scope", "baseline" if label == "Baseline" else "—"))} / {e(data.get("new_dmesg_lines", "—"))} / {event_count}</td></tr>')
    parts.append('</tbody></table></div><p class="subtle">Zero fault signatures means no matches against the selected panic/oops/atomic/OOM/lockup/I/O/watchdog rules. Other warnings may still be present. Pre-reboot history is preserved separately from the new boot log.</p></section>')
    parts.append('<footer><span>Generated from local artifacts. Raw UART, lease credentials and full console dumps are excluded.</span><span>Flipper One · qualification evidence</span></footer></main></body></html>')
    return ''.join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.output.is_symlink() or args.output.suffix.lower() not in ('.html', '.htm'):
            raise ReportError('Output must be a regular .html or .htm path')
        document = render(args.results)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=args.output.parent,
                                         prefix='.nightly-report-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(document)
        try:
            os.replace(temporary, args.output)
        finally:
            temporary.unlink(missing_ok=True)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError) as error:
        print('report generation failed: ' + (str(error) if isinstance(error, ReportError) else type(error).__name__), file=sys.stderr)
        return 1
    print(f'Report written: {args.output}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
