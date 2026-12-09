"""Sanitize native records and bounded evidence at the publication boundary."""
import json
import os
import re
import time

import pytest

from fone_testing.reporting.allure.inputs import Evidence
from fone_testing.reporting.allure.metric_definitions import METRICS
from fone_testing.reporting.evidence import redaction, strict_json
from fone_testing.reporting.evidence.sanitize import Sanitizer, sanitize_artifact, sanitize_results
from fone_testing.runtime.paths import ALLURE_ASSETS
from fone_testing.reporting.evidence.files import (
    SanitizationError, safe_attachment_path, open_readonly, read_file,
)


KEY = '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----'
MASKED = [
    ('sshpass -p hunter2 ssh root@192.0.2.1 true', 'sshpass -p [redacted] ssh root@192.0.2.1 true'),
    ("sshpass -p 'two words' ssh host", 'sshpass -p [redacted] ssh host'),
    ('SSHPASS=hunter2 sshpass -e ssh host', 'SSHPASS=[redacted] sshpass -e ssh host'),
    ('Authorization: Bearer abc.def-123', 'Authorization: [redacted] [redacted]'),
    ('curl -H "X: Bearer abc.def-123"', 'curl -H "X: Bearer [redacted]"'),
    ('https://user:hunter2@example.test/path', 'https://[redacted]@example.test/path'),
    ('wifi_password=hunter2, next', 'wifi_password=[redacted], next'),
    ('nmcli dev wifi connect lab password hunter2', 'nmcli dev wifi connect lab password [redacted]'),
    ('psk=CorrectHorseBattery', 'psk=[redacted]'),
    ('802-11-wireless-security.psk: CorrectHorseBattery', '802-11-wireless-security.psk: [redacted]'),
    ('passphrase="correct horse"', 'passphrase=[redacted]'),
    ('api_key: abc123def', 'api_key: [redacted]'),
    ('identity:\n' + KEY + '\ndone', 'identity:\n[redacted private key]\ndone'),
    ('-----BEGIN RSA PRIVATE KEY-----\ntruncated', '[redacted private key]'),
]
UNTOUCHED = [
    'key-mgmt wpa-psk',
    'security wpa2-psk on 5ghz',
    'Invalid prepared SSH username',
    'Expected one pinned DUT SSH host key',
    'BAT.level: 97%',
]


@pytest.mark.parametrize('text, expected', MASKED)
def test_a_credential_is_masked_without_knowing_its_value(text, expected):
    assert redaction.clean_text(text) == expected


@pytest.mark.parametrize('text', UNTOUCHED)
def test_ordinary_diagnostics_are_left_readable(text):
    assert redaction.clean_text(text) == text


def test_every_reporting_boundary_applies_the_same_rules(tmp_path):
    evidence = Evidence(tmp_path)
    for text, expected in MASKED:
        assert Sanitizer().clean_text(text) == expected
        assert evidence.clean(text) == expected


def test_known_literals_are_masked_in_any_position_and_overlap():
    assert redaction.scrub_text('ab hunter2hunter2 cd', ['hunter2', 'hunter2hunter2']) == 'ab [redacted] cd'
    assert redaction.scrub_text('Default credentials are root/flipper\nok') == '[redacted]\nok'
    assert redaction.scrub_json({'Token': 'x', 'nested': [{'psk': 1, 'ssid': 'lab hunter2'}]}, ['hunter2']) == {
        'Token': '[redacted]', 'nested': [{'psk': '[redacted]', 'ssid': 'lab [redacted]'}]}


def test_a_flag_under_a_credential_like_name_is_not_learned_as_a_secret():
    value = {'password_required': 'no', 'token_count': '5', 'wifi': {'psk': 'CorrectHorseBattery'},
             'accounts': [{'password': 'hunter2'}], 'secret': '[redacted]'}
    assert sorted(redaction.sensitive_values(value)) == ['CorrectHorseBattery', 'hunter2']
    assert redaction.environment_secrets({'CI_TOKEN_AUTH_ENABLED': '1', 'PASSWORD_STORE_ENABLE': 'true',
                                          'ALLURE_TOKEN': 'abc123', 'AWS_ACCESS_KEY_ID': 'AKIA1', 'HOME': '/root'}) == {
        'abc123', 'AKIA1'}
    sanitizer = Sanitizer.from_environment({'CI_TOKEN_AUTH_ENABLED': '1'})
    sanitizer.discover(value)
    assert sanitizer.clean_json({'status': 'normal operation, 1 of 5'}) == {'status': 'normal operation, 1 of 5'}
    # What a caller registers explicitly is always masked, however short.
    sanitizer.register_secret('no')
    assert sanitizer.clean_text('normal') == '[redacted]rmal'


def test_long_hyphenated_text_is_cleaned_in_linear_time():
    text = 'ab-' * 60_000
    started = time.perf_counter()
    assert redaction.clean_text(text) == text
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize('body', ['{"a": 1, "a": 2}', '{"a": NaN}', '[Infinity]', '{"a": 1e999}', '{"a":', b'\xff'])
def test_strict_json_rejects_ambiguous_and_non_finite_input(body):
    with pytest.raises(ValueError, match='^Invalid JSON$'):
        strict_json.loads(body)
    assert strict_json.loads('{"a": [1.5, null, "x"]}') == {'a': [1.5, None, 'x']}


def test_a_damaged_artifact_is_scrubbed_as_text_and_never_stops_the_others(tmp_path):
    files = {'partial.json': '{"report": {"note": "hunter2", "ok": tr', 'blank.jsonl': '{"a": "hunter2"}\n\n{"b": 1}\n',
             'broken.xml': '<testsuite><case name="hunter2">', 'good.xml': '<s a="hunter2">hunter2<c/>hunter2</s>',
             'good.json': '{"password": "x", "note": "hunter2"}', 'ssh.log': 'banner hunter2\n'}
    for name, body in files.items():
        (tmp_path / name).write_text(body)
    for path in sorted(tmp_path.iterdir()):
        sanitize_artifact(path, ['hunter2'])
    assert all('hunter2' not in path.read_text() for path in tmp_path.iterdir())
    assert json.loads((tmp_path / 'good.json').read_text()) == {'password': '[redacted]', 'note': '[redacted]'}
    assert [json.loads(row) for row in (tmp_path / 'blank.jsonl').read_text().splitlines()] == [{'a': '[redacted]'}, {'b': 1}]
    assert '<c />' in (tmp_path / 'good.xml').read_text()


def test_metric_schema_defines_supported_titles_units_and_chart_directions():
    schema = json.loads((ALLURE_ASSETS / 'metric-definitions.json').read_text())
    assert {key: tuple(row[:2]) for key, row in schema.items()} == METRICS
    assert all(len(row) == 4 and row[2] in ('higher', 'lower') and row[3] for row in schema.values())


@pytest.mark.parametrize('secret', ["it's-console-PW", 'say "x" pw', 'back\\slash-pw', 'пароль-консоли', "mix'd \"пароль\"\\"])
def test_a_secret_is_masked_as_a_shell_word_and_as_a_json_string(secret):
    import shlex
    for text in (shlex.join(['fo', 'uart', '--', secret]), shlex.join(['ssh', 'host', shlex.join(['echo', secret])]),
                 json.dumps({'note': secret}), json.dumps({'note': secret}, ensure_ascii=False), 'plain ' + secret):
        cleaned = redaction.scrub_text(text, [secret])
        assert '[redacted]' in cleaned, text
        for fragment in re.findall(r'[^\W\d_]{2,}', secret):
            assert fragment not in cleaned, (text, cleaned)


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


def test_regular_file_is_read_without_a_platform_nofollow_flag(tmp_path, monkeypatch):
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    path = tmp_path / 'evidence.txt'
    path.write_bytes(b'selected evidence')
    assert read_file(path) == b'selected evidence'


def test_replaced_file_is_rejected_before_any_content_is_read(tmp_path, monkeypatch):
    path, replacement = tmp_path / 'evidence.txt', tmp_path / 'replacement.txt'
    path.write_bytes(b'original')
    replacement.write_bytes(b'unselected evidence')
    original_open = os.open
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    def replace_before_open(filename, flags):
        replacement.replace(path)
        return original_open(filename, flags)
    monkeypatch.setattr(os, 'open', replace_before_open)
    with pytest.raises(OSError, match='changed while opening'):
        open_readonly(path)
