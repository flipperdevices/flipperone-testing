"""Publish measured workload values, without inventing test results.

The DUT remains a standard-library workload executor. Run diagnostics are exported
after the final pytest reports; outcomes come exclusively from pytest.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from fone_testing.reporting.evidence.sanitize import MIME

from .measurements import Measurements, METRIC_KEYS, clean

RUN_DIAGNOSTICS = Path('diagnostics/report')


def write_run_diagnostics(results, attachments, sanitizer):
    """Keep the final run observations separate from individual test outcomes."""
    directory = Path(results) / RUN_DIAGNOSTICS
    directory.mkdir(parents=True, exist_ok=False)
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
