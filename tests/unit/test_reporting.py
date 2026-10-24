"""Native adapter contracts: local subprocesses and synthetic leases only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from reporting.sanitize import Sanitizer, SanitizationError, safe_attachment_path, sanitize_results


REPO = Path(__file__).resolve().parents[2]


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
    (tmp_path / 'fo-run.json').write_text('{"schema":1}')
    (tmp_path / 'fo-metrics.json').write_text('{"cpu_seconds":120}')
    (tmp_path / 'sample-perf.json').write_text('[{"id":"x","key":"x","value":1,"start":1,"stop":2}]')
    (tmp_path / 'sample-result.json').write_text(json.dumps({'fullName': 'case', 'attachments': [
        {'name': 'Temperature', 'source': 'chart-attachment.svg', 'type': 'image/svg+xml'}]}))
    (tmp_path / 'chart-attachment.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>42°C</text></svg>')
    assert sanitize_results(tmp_path, Sanitizer())['sanitizer_source'] == 'fo-native-v1'
    (tmp_path / 'sample-perf.json').write_text('[{"id":"x","key":"x","value":"fast","start":1,"stop":2}]')
    with pytest.raises(SanitizationError, match='finite'):
        sanitize_results(tmp_path, Sanitizer())


def run_pytest(tmp_path, source, *, run_id='10', checkpoint='before', suite='synthetic', wrapper=False):
    if importlib.util.find_spec('allure_pytest') is None:
        pytest.skip('Install requirements-test.txt to run the native adapter integration tests')
    directory = tmp_path / ('run-' + run_id + '-' + checkpoint)
    directory.mkdir()
    (directory / 'conftest.py').write_text('pytest_plugins = ["reporting.pytest_plugin"]\n')
    (directory / 'test_sample.py').write_text(source)
    lease = directory / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'network': {'password': 'synthetic-private-value'}}]}))
    pytest_args = ['-q', str(directory / 'test_sample.py'), '--fo-checkpoint', checkpoint,
                   '--fo-workload-profile', 'cpu120']
    if wrapper:
        command = [sys.executable, '-m', 'reporting.run', '--suite', suite, '--no-html',
                   '--results', str(directory / 'results'), '--', *pytest_args]
        results = directory / 'results/allure-results'
    else:
        command = [sys.executable, '-m', 'pytest', *pytest_args, '--alluredir', str(directory / 'results')]
        results = directory / 'results'
    result = subprocess.run(command, cwd=directory, capture_output=True, text=True,
                            env={**os.environ, 'PYTHONPATH': str(REPO), 'FO_LEASE': str(lease),
                                 'GITHUB_RUN_ID': run_id, 'FO_SUITE': 'linux' if wrapper else suite,
                                 'FO_REPORT_SUITE': suite,
                                 'FO_TEST_STDOUT': 'RAW_UART_MUST_NOT_BE_CAPTURED'}, timeout=30)
    records = [json.loads(p.read_text()) for p in results.glob('*-result.json')]
    return result, results, records


def test_native_adapter_preserves_assertion_and_setup_failures_without_capture(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
import json, os, pytest
@pytest.fixture
def broken():
    raise RuntimeError(json.load(open(os.environ['FO_LEASE']))['duts'][0]['network']['password'])
def test_setup_failure(broken):
    assert False
def test_assertion_failure(reporting):
    value = json.load(open(os.environ['FO_LEASE']))['duts'][0]['network']['password']
    print(os.environ['FO_TEST_STDOUT'] + value)
    reporting.attach_json('Selected state', {'password': value, 'state': 'linux'})
    with reporting.step('Check selected state'):
        assert value == 'unexpected', value
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert {record['status'] for record in records} == {'broken', 'failed'}
    body = '\n'.join(path.read_text() for path in directory.iterdir())
    assert 'synthetic-private-value' not in body
    assert 'RAW_UART_MUST_NOT_BE_CAPTURED' not in body
    assert not any(attachment['name'] in ('stdout', 'stderr', 'log')
                   for record in records for attachment in record.get('attachments', []))
    metadata = json.loads((directory / 'fo-run.json').read_text())
    assert metadata['pytest_exit_code'] == 1
    assert metadata['counts'] == {'passed': 0, 'failed': 1, 'skipped': 0, 'errors': 1}
    assert metadata['sanitization']['status'] == 'passed'
    assert metadata['result_ids'] == sorted(record['uuid'] for record in records)
    assert metadata['result_count'] == len(records) == 2


def test_native_history_excludes_run_identity_but_keeps_checkpoint(tmp_path):
    source = 'def test_check(reporting):\n    reporting.attach_text("Health", "healthy")\n'
    ids = []
    for run_id, checkpoint in [('10', 'before'), ('11', 'before'), ('12', 'after-reboot')]:
        result, _, records = run_pytest(tmp_path, source, run_id=run_id, checkpoint=checkpoint)
        assert result.returncode == 0, result.stdout + result.stderr
        ids.append(records[0]['historyId'])
    assert ids[0] == ids[1]
    assert ids[0] != ids[2]


def test_native_history_keeps_linux_and_mcu_execution_contexts_separate(tmp_path):
    source = 'def test_contract():\n    assert True\n'
    history = []
    for run_id, suite in [('30', 'mcu'), ('31', 'linux'), ('32', 'mcu')]:
        result, _, records = run_pytest(tmp_path, source, run_id=run_id, suite=suite)
        assert result.returncode == 0, result.stdout + result.stderr
        history.append(records[0]['historyId'])
    assert history[0] != history[1]
    assert history[0] == history[2]


def test_distinct_bytes_parameter_cases_keep_separate_history_across_runs(tmp_path):
    source = '''
import pytest
@pytest.mark.parametrize('payload,length', [(b'bytesA', None), (b'bytesB', None)])
def test_download(payload, length):
    assert payload and length is None
'''
    histories = []
    for run_id in ('40', '41'):
        result, _, records = run_pytest(tmp_path, source, run_id=run_id)
        assert result.returncode == 0, result.stdout + result.stderr
        assert len(records) == 2
        # The official adapter's representation alone cannot distinguish these.
        assert len({p['value'] for r in records for p in r['parameters'] if p['name'] == 'payload'}) == 1
        cases = {next(p['value'] for p in r['parameters'] if p['name'] == 'case_id'): r['historyId']
                 for r in records}
        assert set(cases) == {"'bytesA-None'", "'bytesB-None'"}
        assert len(set(cases.values())) == 2
        assert all(next(p['excluded'] for p in r['parameters'] if p['name'] == 'run_id') for r in records)
        histories.append(cases)
    assert histories[0] == histories[1]


def test_wrapper_preserves_functional_suite_and_records_separate_report_identity(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
import os
def test_linux_contract():
    assert os.environ['FO_SUITE'] == 'linux'
    assert os.environ['FO_REPORT_SUITE'] == 'linux-smoke'
''', suite='linux-smoke', wrapper=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((directory / 'fo-run.json').read_text())['suite'] == 'linux-smoke'
    assert next(p['value'] for p in records[0]['parameters'] if p['name'] == 'suite') == "'linux-smoke'"


def test_repeated_sanitization_accepts_metadata_attachment_counts(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
def test_failure(reporting):
    reporting.attach_json('Selected measurements', {'temperature_c': 42})
    assert False, 'Intentional fixture failure'
''')
    assert result.returncode == 1, result.stdout + result.stderr
    info = json.loads((directory / 'fo-run.json').read_text())
    assert info['sanitization']['attachments'] == 1
    assert Sanitizer().sanitize_results(directory)['attachments'] == 1
    assert records[0]['status'] == 'failed'


def test_per_item_checkpoint_identity_is_recorded_before_fixture_setup(tmp_path):
    result, _, records = run_pytest(tmp_path, '''
import pytest
@pytest.mark.parametrize('checkpoint', ['before', 'after-stress'])
def test_checkpoint(checkpoint):
    assert checkpoint
@pytest.mark.fo_checkpoint('after-reboot')
def test_marker():
    assert True
''')
    assert result.returncode == 0, result.stdout + result.stderr
    values = {p['value'] for record in records for p in record['parameters'] if p['name'] == 'checkpoint'}
    assert values == {"'before'", "'after-stress'", "'after-reboot'"}


def test_generic_facade_preserves_csv_svg_and_boundary_failure_cannot_be_green(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
def test_charts(reporting):
    reporting.attach('Samples', b'time,value\\n0,42\\n', 'text/csv')
    reporting.attach('Chart', '<svg xmlns="http://www.w3.org/2000/svg"><text>42</text></svg>', 'image/svg+xml')
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert {a['type'] for a in records[0]['attachments']} == {'text/csv', 'image/svg+xml'}
    result, directory, _ = run_pytest(tmp_path, '''
import allure
def test_unsupported_binary():
    allure.attach('unapproved', name='arbitrary document', attachment_type='text/html', extension='html')
''', run_id='20')
    assert result.returncode == 3, result.stdout + result.stderr
    metadata = json.loads((directory / 'fo-run.json').read_text())
    assert metadata['pytest_exit_code'] == 3
    assert metadata['sanitization']['status'] == 'failed'


@pytest.mark.parametrize('interruption', ['setup', 'call', 'teardown'])
def test_interruption_marks_the_actual_item_broken_and_preserves_exit_two(tmp_path, interruption):
    source = '''
import pytest
@pytest.fixture
def stage():
    SETUP
    yield
    TEARDOWN
def test_completed():
    assert True
def test_interrupted(stage, reporting):
    with reporting.step('Execute bounded check'):
        CALL
def test_must_not_run():
    assert True
'''
    for stage in ('setup', 'call', 'teardown'):
        source = source.replace(stage.upper(), 'raise KeyboardInterrupt()' if stage == interruption else 'pass')
    result, directory, records = run_pytest(tmp_path, source)
    assert result.returncode == 2, result.stdout + result.stderr
    assert {r['name']: r['status'] for r in records} == {
        'test_completed': 'passed', 'test_interrupted': 'broken'}
    interrupted = next(r for r in records if r['name'] == 'test_interrupted')
    assert 'KeyboardInterrupt' in interrupted['statusDetails']['message']
    assert interrupted['fullName'].endswith('#test_interrupted')
    metadata = json.loads((directory / 'fo-run.json').read_text())
    assert metadata['pytest_exit_code'] == 2
    assert metadata['counts'] == {'passed': 1, 'failed': 0, 'skipped': 0, 'errors': 1}


def test_component_and_test_decorators_emit_nested_safe_native_steps(tmp_path):
    proc, directory, records = run_pytest(tmp_path, '''
from types import SimpleNamespace
import pytest
from reporting.steps import step
from system_tests.component import Component

class Device(Component):
    @step('Read component state')
    def read(self, passphrase):
        self.reporting.register_secret(passphrase)
        self.attach('Selected state', {'state': 'ready'})
        return 'ready'

@pytest.mark.parametrize('expected', ['ready', 'wrong'])
@step('Verify the expected component state')
def test_component(reporting, expected):
    device = Device(SimpleNamespace(reporting=reporting))
    assert device.read('fresh-private-passphrase') == expected
''')
    assert proc.returncode == 1
    assert {row['status'] for row in records} == {'passed', 'failed'}
    for row in records:
        parent = row['steps'][0]
        assert parent['name'] == 'Verify the expected component state'
        assert parent['status'] == row['status']
        child = parent['steps'][0]
        assert child['name'] == 'Read component state'
        assert child['status'] == 'passed'
        assert child['attachments'][0]['name'] == 'Selected state'
        assert 'fresh-private-passphrase' not in json.dumps(row)
        assert not child.get('parameters'), 'Arguments must not be captured automatically'
    assert all('fresh-private-passphrase' not in p.read_text() for p in directory.iterdir())
