"""Publish measured workload values, without inventing test results.

The DUT remains a standard-library workload executor. Its bounded diagnostics
are attached to the native pytest fixture that collected them; test outcomes
come exclusively from pytest, not the archived-report converter.
"""
from __future__ import annotations

import json
from pathlib import Path

from nightly.allure_export import Export, METRIC_KEYS, clean


def collect_measurements(results, native_dir):
    exporter = Export(results)
    exporter.measurements()
    # Reuse the existing allowlisted attachment construction, but never export
    # its synthetic phase/device/controller test records into a live run.
    selected_attachments = exporter.diagnostic_attachments()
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
    directory = Path(native_dir)
    directory.mkdir(parents=True, exist_ok=True)
    value = clean({'schema': 1, 'profile_id': exporter.profile_id, 'metrics': metrics,
                   'diagnostics': exporter.diagnostics, 'missing': exporter.missing}, exporter.evidence)
    (directory / 'nightly-metrics-perf.json').write_text(json.dumps(value['metrics'], allow_nan=False) + '\n')
    (directory / 'fo-metrics.json').write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    attachments = []
    for attachment in selected_attachments:
        if not attachment:
            continue
        attachments.append((attachment['name'], exporter.files[attachment['source']], attachment['type']))
    return {**value, 'attachments': attachments}
