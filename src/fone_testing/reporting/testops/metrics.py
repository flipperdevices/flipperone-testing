"""Publish workload diagnostics as launch attachments, not extra test results."""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import uuid

from fone_testing.reporting.allure.finish import https_url
from fone_testing.reporting.evidence.sanitize import read_file, Sanitizer

ENDPOINT = 'https://flipper.testops.cloud'
PROJECT_ID = 397
DEFINITIONS = {
    'cpu.bogo_ops_per_second': ('CPU stress throughput (bogo)', 'ops/s'),
    'cpu.peak_temperature_c': ('Peak CPU temperature', '°C'),
    'memory.duration_seconds': ('Memory check duration', 's'),
    'ufs.write_mib_s': ('UFS write throughput', 'MiB/s'),
    'ufs.read_mib_s': ('UFS verified read throughput', 'MiB/s'),
    'ethernet.forward_mbit_s': ('Ethernet forward throughput', 'Mbit/s'),
    'ethernet.reverse_mbit_s': ('Ethernet reverse throughput', 'Mbit/s'),
    'diagnostics.i2c_recoveries': ('I²C recoveries', 'count'),
    'diagnostics.battery_errors': ('Battery errors', 'count'),
    'diagnostics.rx_drops': ('RX drops', 'count'),
    'diagnostics.tcp_retransmits_forward': ('TCP retransmits, forward', 'count'),
    'diagnostics.tcp_retransmits_reverse': ('TCP retransmits, reverse', 'count'),
}


def read_json(path, root):
    return json.loads(read_file(path, root=root, limit=4 * 1024 * 1024))


def measured_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def bundle(report, report_url=None):
    """Consume the finalized sanitized export; retain zeros and explicit missing data."""
    report = Path(report)
    audit = read_json(report / 'audit.json', report)
    run = audit['run']
    scope = ''
    if 'attempt' in run:
        if (not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', str(run['id']))
                or not re.fullmatch(r'[1-9][0-9]*', str(run['attempt']))):
            raise ValueError('Invalid source run or attempt')
        scope = '-' + str(run['id']) + '-attempt-' + str(run['attempt'])
    if audit.get('suite') != 'nightly-linux':
        raise ValueError('Only nightly workload metrics can be published')
    profiles = audit.get('profile_ids', [audit.get('profile_id')])
    if len(profiles) != 1 or not isinstance(profiles[0], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', profiles[0]):
        raise ValueError('Metrics need exactly one valid workload profile')
    profile = profiles[0]
    values = {}
    for metric in audit['metrics']:
        prefix = profile + '.'
        key = metric['key'].removeprefix(prefix)
        if not metric['key'].startswith(prefix) or key not in DEFINITIONS or key in values:
            raise ValueError('Unsupported or duplicate workload metric')
        if not all(measured_number(metric.get(k)) for k in ('value', 'start', 'stop')) or not 0 <= metric['start'] <= metric['stop']:
            raise ValueError('Metric values and timestamps must be finite and chronological')
        values[key] = metric
    rows = []
    for key, (title, unit) in DEFINITIONS.items():
        metric = values.get(key, {})
        rows.append({'profile': profile, 'metric': key, 'title': title,
                     'value': metric.get('value'), 'unit': unit,
                     'start_ms': metric.get('start'), 'stop_ms': metric.get('stop'),
                     'state': 'measured' if key in values else 'missing'})
    report_url = https_url(report_url)
    document = {'schema': 1, 'run': audit['run'], 'profile': profile,
                'report_url': report_url, 'metrics': rows,
                'note': 'Measured diagnostics; no performance thresholds change test verdicts.'}
    sanitizer = Sanitizer.from_environment()
    document = sanitizer.clean_json(document)
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    table = ''.join('<tr>' + ''.join('<td>' + html.escape(str(v)) + '</td>' for v in
                    (row['title'], row['value'] if row['state'] == 'measured' else 'Missing', row['unit'])) + '</tr>'
                    for row in rows)
    link = ('<p><a href="' + html.escape(report_url, quote=True) + '">Allure HTML report — metric history and comparisons</a></p>') if report_url else ''
    page = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Nightly workload metrics</title>'
            '<style>body{font:16px system-ui;max-width:960px;margin:32px auto;padding:0 16px}'
            'table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:8px;text-align:left}'
            'th{background:#eee}</style><h1>Nightly workload metrics</h1><p>Profile: ' + html.escape(profile) + '</p>'
            '<p>Run: ' + html.escape(str(run['id']))
            + (' · attempt ' + str(run['attempt']) if scope else '') + '</p>' + link +
            '<table><thead><tr><th>Metric</th><th>Value</th><th>Unit</th></tr></thead><tbody>' + table + '</tbody></table>'
            '<p>Missing means no measurement was recorded. These diagnostics do not change test verdicts.</p></html>')
    files = {'nightly-metrics.html': ('text/html', page.encode()),
             'nightly-metrics.json': ('application/json', (json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode()),
             'nightly-metrics.csv': ('text/csv', text.getvalue().encode())}
    native = report / 'allure-results'
    graphs = set()

    def collect(value):
        if isinstance(value, dict):
            for attachment in value.get('attachments', []):
                if attachment.get('name') == 'Temperature over time' and attachment.get('type') == 'image/svg+xml':
                    graphs.add(attachment['source'])
            for key, child in value.items():
                if key != 'attachments':
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    for path in sorted(native.glob('*.json')):
        if path.name.endswith(('-result.json', '-container.json')):
            collect(read_json(path, native))
    if len(graphs) > 1:
        raise ValueError('Ambiguous temperature graph for this workload profile')
    if graphs:
        source = next(iter(graphs))
        if Path(source).name != source:
            raise ValueError('Attachment source must be a flat filename')
        svg = read_file(native / source, root=native, limit=4 * 1024 * 1024).decode()
        files['nightly-temperature.svg'] = ('image/svg+xml', sanitizer.clean_svg(svg).encode())
    # A rerun may share its TestOps launch with earlier attempts. Preserve their
    # metrics while retaining byte-for-byte replay checks within each attempt.
    # Saved reports predating attempt metadata keep their original filenames.
    files = {Path(name).stem + scope + Path(name).suffix: value for name, value in files.items()}
    return document, files


class Client:
    def __init__(self, token):
        if not token:
            raise ValueError('ALLURE_TOKEN is required')
        self.bearer = None
        body = urlencode({'grant_type': 'apitoken', 'scope': 'openid', 'token': token}).encode()
        self.bearer = self.request('POST', '/api/uaa/oauth/token', body,
                                   'application/x-www-form-urlencoded')['access_token']

    def request(self, method, path, data=None, content_type=None, *, raw=False):
        headers = {'Accept': 'application/json', 'User-Agent': 'fone-system-testing-metrics/1'}
        if self.bearer:
            headers['Authorization'] = 'Bearer ' + self.bearer
        if content_type:
            headers['Content-Type'] = content_type
        request = Request(ENDPOINT + path, data=data, headers=headers, method=method)
        with urlopen(request, timeout=30) as response:
            body = response.read(8 * 1024 * 1024 + 1)
        if len(body) > 8 * 1024 * 1024:
            raise ValueError('TestOps response exceeds size limit')
        return body if raw else json.loads(body) if body else None

    def upload(self, launch_id, name, mime, content):
        boundary = 'fone-' + uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                f'Content-Type: {mime}\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
        result = self.request('POST', f'/api/launch/attachment?launchId={launch_id}', body,
                              'multipart/form-data; boundary=' + boundary)
        if len(result) != 1:
            raise ValueError('TestOps returned an unexpected attachment count')
        return result[0]


def publish(report, client, *, report_url=None):
    report = Path(report)
    target = read_json(report / 'testops.json', report)
    url = urlsplit(target['launch_url'])
    if target.get('project_id') != PROJECT_ID or url.scheme != 'https' or url.netloc != 'flipper.testops.cloud' or not re.fullmatch(r'/launch/[0-9]+', url.path) or url.query or url.fragment:
        raise ValueError('Unexpected TestOps project or launch')
    launch_id = int(url.path.rsplit('/', 1)[1])
    launch = client.request('GET', f'/api/launch/{launch_id}')
    if launch['projectId'] != PROJECT_ID:
        raise ValueError('TestOps launch belongs to another project')
    document, files = bundle(report, report_url)
    existing = {}
    for page in range(100):
        result = client.request('GET', f'/api/launch/attachment?launchId={launch_id}&size=100&page={page}')
        for item in result['content']:
            if item['name'] in existing:
                raise ValueError('Duplicate attachment names in TestOps launch')
            existing[item['name']] = item
        if result.get('last', True):
            break
    else:
        raise ValueError('Too many launch attachments')
    verified = []
    for name, (mime, content) in files.items():
        item = existing.get(name)
        if item is None:
            item = client.upload(launch_id, name, mime, content)
        downloaded = client.request('GET', f"/api/launch/attachment/{item['id']}/content", raw=True)
        if downloaded != content:
            raise ValueError(f'Attachment content mismatch: {name}; refusing overwrite')
        verified.append({'name': name, 'id': item['id'], 'bytes': len(content),
                         'sha256': hashlib.sha256(content).hexdigest()})
    if report_url:
        links = launch.get('links') or []
        if not any(link.get('url') == report_url for link in links):
            links.append({'name': 'Allure report — metric history', 'type': 'link', 'url': report_url})
            client.request('PATCH', f'/api/launch/{launch_id}', json.dumps({'links': links}).encode(), 'application/json')
        observed = client.request('GET', f'/api/launch/{launch_id}')
        if not any(link.get('url') == report_url for link in observed.get('links', [])):
            raise ValueError('Allure report link was not saved')
    result = {'schema': 1, 'status': 'verified', 'launch_url': target['launch_url'],
              'metric_count': sum(row['state'] == 'measured' for row in document['metrics']),
              'missing_metrics': [row['metric'] for row in document['metrics'] if row['state'] == 'missing'],
              'temperature_graph': any(mime == 'image/svg+xml' for mime, content in files.values()),
              'report_url': report_url, 'attachments': verified}
    (report / 'testops-metrics-publication.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--report-url')
    args = parser.parse_args()
    report_url = args.report_url or None
    publication = args.report / 'publication.json'
    if not report_url and publication.exists():
        info = read_json(publication, args.report)
        if info.get('status') == 'published':
            report_url = info.get('report_url')
    # Validate the export and URL before authentication or any server writes.
    bundle(args.report, report_url)
    result = publish(args.report, Client(os.environ.get('ALLURE_TOKEN')), report_url=report_url)
    print(json.dumps(result))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as stream:
            stream.write(f"\n[TestOps workload metrics]({result['launch_url']}/attachments): "
                         f"{result['metric_count']} measurements; {len(result['attachments'])} verified files.\n")


if __name__ == '__main__':
    main()
