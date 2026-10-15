#!/usr/bin/env python3
"""Render a reproducible Allure pilot from four archived qualification runs."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

try:
    from .publish_report import DEFAULT_BUCKET, DEFAULT_REGION, MAX_REPORT_BYTES, object_key, public_url
except ImportError:
    from publish_report import DEFAULT_BUCKET, DEFAULT_REGION, MAX_REPORT_BYTES, object_key, public_url


RUNS = (
    ('38725128580', 'Failed dev installation', '38727230609'),
    ('38727230609', 'Original 1200-second CPU qualification', None),
    ('38740590181', '60-second CPU qualification', None),
    ('38746796447', '120-second CPU qualification', None),
)
PREFIX = 'runner-logs/fo-lab-sandbox/linux-allure-preview'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True,
                        help='Directory containing one subdirectory per source Actions run ID')
    parser.add_argument('--output', type=Path, required=True,
                        help='New directory for generated reports and history')
    parser.add_argument('--publication-run-id', required=True)
    parser.add_argument('--publication-attempt', default='1')
    args = parser.parse_args(argv)
    inputs, output = args.inputs.resolve(), args.output.resolve()
    if inputs == output or inputs in output.parents or output in inputs.parents:
        parser.error('Input and output trees must be separate')
    if args.inputs.is_symlink() or args.output.is_symlink():
        parser.error('Input and output roots must not be symlinks')
    if output.exists() and any(output.iterdir()):
        parser.error('Output must be empty to avoid mixing runs or appending history twice')
    # Validate the destination identity before producing any report files.
    urls = {run: public_url(DEFAULT_BUCKET, DEFAULT_REGION, None,
                           object_key(f'{PREFIX}/{run}', args.publication_run_id,
                                      args.publication_attempt)) for run, _, _ in RUNS}
    for run, _, _ in RUNS:
        source = inputs / run
        if source.is_symlink() or not source.is_dir():
            parser.error(f'Missing regular source directory for Actions run {run}')

    here = Path(__file__).resolve().parent
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        'schema': 1, 'kind': 'archived-results-pilot', 'allure_version': '3.20.1',
        'publication_run_id': args.publication_run_id,
        'publication_attempt': args.publication_attempt,
        'hardware_run_performed': False, 'schedule_enabled': False,
        'history_note': 'Real launches in chronological order. Metric keys and test identities '
                        'distinguish workload profiles; no synthetic baseline is added.',
        'reports': [],
    }
    manifest_path = output / 'pilot.json'
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    for run, title, reference in RUNS:
        root = output / run
        results = root / 'allure-results'
        command = [sys.executable, str(here / 'allure_export.py'),
                   '--results', str(inputs / run), '--output', str(results),
                   '--run-id', run,
                   '--run-url', f'https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/{run}']
        if reference:
            command.extend(['--profile-reference', str(inputs / reference)])
        subprocess.run(command, check=True)
        subprocess.run(['node', str(here / 'allure/generate.mjs'),
                        '--results', str(results), '--output', str(root / 'report'),
                        '--history', str(output / 'history/history.jsonl'),
                        '--report-url', urls[run]], check=True)
        html = root / 'report/index.html'
        if html.is_symlink() or not html.is_file() or not 0 < html.stat().st_size <= MAX_REPORT_BYTES:
            raise ValueError(f'Run {run}: standalone report is missing or exceeds the publication limit')
        body = html.read_bytes()
        manifest['reports'].append({
            'source_run_id': run, 'title': title,
            'source_run_url': f'https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/{run}',
            'profile_reference_run': reference,
            'report': f'{run}/report/index.html', 'publication_url': urls[run],
            'size_bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
            'export_audit': f'{run}/allure-results/export-audit.json',
        })
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({'reports': len(manifest['reports']), 'manifest': str(manifest_path)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
