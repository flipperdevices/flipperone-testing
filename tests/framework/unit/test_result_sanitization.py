"""Native adapter contracts: local subprocesses and synthetic leases only."""
import json
from pathlib import Path

import pytest

from fone_testing.reporting.evidence.files import SanitizationError, safe_attachment_path
from fone_testing.reporting.evidence.sanitize import Sanitizer, sanitize_results


REPO = Path(__file__).resolve().parents[3]


def test_literal_credentials_and_sensitive_parameters_are_scrubbed(tmp_path):
    secret = 'synthetic-long-password'
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'network': {'password': secret}}]}))
    scrubber = Sanitizer.from_environment({'FO_LEASE': str(lease), 'AWS_SECRET_ACCESS_KEY': 'synthetic-aws-key'})
    value = scrubber.clean_result({'fullName': 'test.check', 'name': secret,
        'parameters': [{'name': 'password', 'value': secret}, {'name': 'run_id', 'value': '123'},
                       {'name': 'checkpoint', 'value': 'before'}],
        'statusDetails': {'message': f'Assertion failed: {secret}; synthetic-aws-key'}})
    body = json.dumps(value)
    assert secret not in body and 'synthetic-aws-key' not in body
    assert value['parameters'][0]['excluded'] is True
    assert value['parameters'][1]['excluded'] is True
    other = scrubber.clean_result({**value, 'parameters': [*value['parameters'][:1],
        {'name': 'run_id', 'value': '456'}, value['parameters'][2]]})
    assert value['historyId'] == other['historyId']


def test_boundary_rejects_links_unknown_files_unbounded_and_active_svg(tmp_path):
    target = tmp_path / 'file.txt'
    target.write_text('small')
    link = tmp_path / 'link.txt'
    link.symlink_to(target)
    with pytest.raises(SanitizationError, match='Symlink'):
        safe_attachment_path(link)
    with pytest.raises(SanitizationError, match='bounded'):
        safe_attachment_path(target, limit=1)
    with pytest.raises(SanitizationError):
        Sanitizer().validate_attachment({'name': 'raw UART', 'source': '../data.txt', 'type': 'text/plain'})
    for xml in ('<svg><script>alert(1)</script></svg>', '<svg><image href="https://example.org/x"/></svg>',
                '<svg onload="alert(1)"/>', '<!DOCTYPE svg><svg/>'):
        with pytest.raises(SanitizationError):
            Sanitizer().clean_svg(xml)
    clean = Sanitizer(['private-label']).clean_svg('<svg xmlns="http://www.w3.org/2000/svg"><text>private-label</text></svg>')
    assert 'http://www.w3.org/2000/svg' in clean and 'private-label' not in clean
    directory = tmp_path / 'results'
    directory.mkdir()
    (directory / 'raw.log').write_text('not an allowed report input')
    with pytest.raises(SanitizationError, match='Unexpected'):
        sanitize_results(directory, Sanitizer())


def test_native_metadata_metrics_and_attachment_references_are_validated(tmp_path):
    (tmp_path / 'fone-run.json').write_text('{"schema":1}')
    (tmp_path / 'fone-metrics.json').write_text('{"cpu_seconds":120}')
    (tmp_path / 'sample-perf.json').write_text('[{"id":"x","key":"x","value":1,"start":1,"stop":2}]')
    (tmp_path / 'sample-result.json').write_text(json.dumps({'fullName': 'case', 'attachments': [
        {'name': 'Temperature', 'source': 'chart-attachment.svg', 'type': 'image/svg+xml'}]}))
    (tmp_path / 'chart-attachment.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>42°C</text></svg>')
    assert sanitize_results(tmp_path, Sanitizer())['sanitizer_source'] == 'fone-native-v1'
    (tmp_path / 'sample-perf.json').write_text('[{"id":"x","key":"x","value":"fast","start":1,"stop":2}]')
    with pytest.raises(SanitizationError, match='finite'):
        sanitize_results(tmp_path, Sanitizer())
