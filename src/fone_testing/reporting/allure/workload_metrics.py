"""Publish measured workload values, without inventing test results.

The DUT remains a standard-library workload executor. Run diagnostics are exported
after the final pytest reports; outcomes come exclusively from pytest.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import os
import shutil
import tempfile

from fone_testing.reporting.evidence.sanitize import MIME

from .measurements import Measurements, METRIC_KEYS, clean

RUN_DIAGNOSTICS = Path('diagnostics/report')


def write_run_diagnostics(results, attachments, sanitizer):
    """Keep the final run observations separate from individual test outcomes."""
    target = Path(results) / RUN_DIAGNOSTICS
    target.parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='.report-', dir=target.parent))
    try:
        for name, content, mime in attachments:
            if mime == 'application/json':
                value = json.loads(content)
                sanitizer.discover(value)
                content = json.dumps(sanitizer.clean_json(value), ensure_ascii=False, allow_nan=False, indent=2).encode()
            else:
                text = content.decode('utf-8')
                content = (sanitizer.clean_svg(text) if mime == 'image/svg+xml' else sanitizer.clean_text(text)).encode()
            filename = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') + MIME[mime]
            (directory / filename).write_bytes(content)
        os.replace(directory, target)
    finally:
        if directory.exists():
            shutil.rmtree(directory)



def collect_measurements(results, native_dir):
    exporter = Measurements(results)
    exporter.measurements()
    # Attach measured diagnostics to the native session; pytest owns outcomes.
    metrics = []
    for key in METRIC_KEYS:
        if key not in exporter.metric_values:
            continue
        if exporter.start is None or exporter.stop is None or exporter.stop < exporter.start:
            exporter.missing.append({'key': key, 'reason': 'Recorded run timestamps unavailable.'})
            continue
        scoped = exporter.profile_id + '.' + key
        metrics.append({'id': scoped, 'key': scoped, 'value': exporter.metric_values[key],
                        'start': exporter.start, 'stop': exporter.stop})
    selected_attachments = exporter.diagnostic_attachments()
    directory = Path(native_dir)
    directory.mkdir(parents=True, exist_ok=True)
    value = clean({'schema': 1, 'profile_id': exporter.profile_id, 'metrics': metrics,
                   'diagnostics': exporter.diagnostics, 'missing': exporter.missing}, exporter.evidence)
    (directory / 'nightly-metrics-perf.json').write_text(json.dumps(value['metrics'], allow_nan=False) + '\n')
    (directory / 'fone-metrics.json').write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    attachments = []
    for attachment in selected_attachments:
        if not attachment:
            continue
        attachments.append((attachment['name'], exporter.files[attachment['source']], attachment['type']))
    return {**value, 'attachments': attachments}


def export_measurements(results, native_dir, sanitizer):
    """Publish the complete export, or leave no successful partial diagnostics."""
    results, native_dir = Path(results), Path(native_dir)
    staging = Path(tempfile.mkdtemp(prefix='.measurements-', dir=results))
    published = []
    try:
        measured = collect_measurements(results, staging / 'native')
        write_run_diagnostics(staging, measured['attachments'], sanitizer)
        native_dir.mkdir(parents=True, exist_ok=True)
        for source in (staging / 'native').iterdir():
            target = native_dir / source.name
            if target.exists():
                raise ValueError('Measurement export already exists')
            os.replace(source, target)
            published.append(target)
        destination = results / RUN_DIAGNOSTICS
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging / RUN_DIAGNOSTICS, destination)
    except BaseException:
        for target in published:
            target.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging)
