"""Native report aggregation must preserve outcomes and reject incomplete runs."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from fone_testing.reporting.allure.finish import CONTEXT_BYTES, context_boundaries, finish


def native(root, *, status='passed', exit_code=0):
    directory = root / 'allure-results'
    directory.mkdir(parents=True)
    (directory / 'one-result.json').write_text(json.dumps({
        'uuid': 'one', 'name': 'One atomic check', 'fullName': 'test_native.one',
        'historyId': 'one', 'testCaseId': 'one', 'status': status,
        'start': 1000, 'stop': 2000, 'labels': [], 'parameters': [], 'attachments': []}))
    (directory / 'fone-run.json').write_text(json.dumps({
        'schema': 1, 'suite': 'unit', 'run_id': 'local', 'started_at': 1000,
        'finished_at': 2000, 'workload_profile': 'default', 'pytest_exit_code': exit_code,
        'result_count': 1, 'result_ids': ['one']}))
    return directory


def renderer(command, **kwargs):
    directory = Path(command[command.index('--output') + 1])
    directory.mkdir()
    (directory / 'index.html').write_text('<html>unit renderer</html>')
    history = Path(command[command.index('--history') + 1])
    history.write_text(history.read_text() + '{"uuid":"unit","timestamp":2000}\n')


def test_success_is_one_native_test_without_aggregate_phase_records(tmp_path):
    source = tmp_path / 'source'
    native(source)
    # Old reporting inputs must not generate extra tests in a native run.
    (source / 'summary.json').write_text('{"status":"passed","phases":[]}')
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit')
    assert result['audit']['counts'] == {'passed': 1}
    assert result['html'].is_file()
    assert len(list((tmp_path / 'output/allure-results').glob('*-result.json'))) == 1


def test_final_report_retains_source_attempt_for_metric_replay(tmp_path):
    source = tmp_path / 'source'
    native(source)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        finish(source, tmp_path / 'output', suite='unit', run_id='123', run_attempt='2')
    audit = json.loads((tmp_path / 'output/audit.json').read_text())
    assert audit['run']['id'] == '123'
    assert audit['run']['attempt'] == '2'


def test_finish_cli_uses_github_attempt_for_the_saved_report(tmp_path, monkeypatch):
    from fone_testing.reporting.allure import finish as finalizer
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
    source = tmp_path / 'source'
    native(source)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        finalizer.main(['--results', str(source), '--output', str(tmp_path / 'output'), '--suite', 'unit'])
    assert json.loads((tmp_path / 'output/audit.json').read_text())['run']['attempt'] == '2'


@pytest.mark.parametrize('exit_code,source_status', [(2, 'success'), (0, 'failure')])
def test_execution_failure_cannot_leave_all_green_report(tmp_path, exit_code, source_status):
    source = tmp_path / 'source'
    native(source, exit_code=exit_code)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status=source_status)
    assert result['audit']['counts'] == {'passed': 1, 'broken': 1}
    assert result['audit']['infrastructure_findings']


def test_failed_native_case_is_not_counted_twice(tmp_path):
    source = tmp_path / 'source'
    native(source, status='failed', exit_code=1)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    assert result['audit']['counts'] == {'failed': 1}


def test_nightly_packages_evidence_after_failure_without_extra_test_results(tmp_path):
    import zipfile
    source = tmp_path / 'source'
    native(source, status='failed', exit_code=1)
    (source / 'mcu-after-reboot-power-info.log').write_text('BAT.level: 165%')
    (source / 'workflow-status.json').write_text('{"status":"failure"}')
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer) as render:
        result = finish(source, tmp_path / 'output', suite='nightly-linux', source_status='failure')
    assert result['audit']['counts'] == {'failed': 1}
    assert '--evidence' in render.call_args.args[0]
    with zipfile.ZipFile(tmp_path / 'output/evidence/run-evidence.zip') as archive:
        assert archive.read('runner/mcu-after-reboot-power-info.log') == b'BAT.level: 165%'
        assert json.loads(archive.read('native/one-result.json'))['status'] == 'failed'


def test_empty_early_failure_still_has_explicit_broken_report(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    assert result['audit']['counts'] == {'broken': 1}


def test_early_failure_preserves_preparation_outcomes_and_source_boundaries(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    secret = 'synthetic-context-secret'
    monkeypatch.setenv('QA_AWS_SECRET_ACCESS_KEY', secret)
    (source / 'run-origin.json').write_text(json.dumps({'created_at': '2026-10-15T10:00:00Z'}))
    (source / 'workflow-status.json').write_text(json.dumps({
        'status': 'failure', 'finished_at': '2026-10-15T10:06:00Z',
        'steps': {'preparation': 'failure', 'selection': 'success', 'qualify': 'skipped'},
        'upstream_preparation': {'result': 'failure', 'started_at': '2026-10-15T10:01:00Z',
                                 'finished_at': '2026-10-15T10:05:00Z'},
        'password': secret, 'detail': 'Sensitive literal: ' + secret}))
    (source / 'unrelated.log').write_text('NEVER_ATTACH_RAW_LOG')
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    audit = result['audit']
    assert audit['counts'] == {'broken': 1}
    assert audit['run']['started_at'] == 1792058400000
    assert audit['run']['finished_at'] == 1792058760000
    assert audit['run']['timing_source'] == 'workflow-status-metadata'
    output = tmp_path / 'output/allure-results'
    record = json.loads(next(output.glob('*-result.json')).read_text())
    message = record['statusDetails']['message']
    assert 'preparation=failure' in message and 'qualify=skipped' in message
    assert 'upstream preparation=failure' in message
    attachment = json.loads((output / record['attachments'][0]['source']).read_text())
    assert set(attachment) == {'workflow-status.json', 'run-origin.json'}
    body = '\n'.join(path.read_text() for path in output.iterdir())
    assert secret not in body and 'NEVER_ATTACH_RAW_LOG' not in body
    assert attachment['workflow-status.json']['password'] == '[redacted]'


@pytest.mark.parametrize('bad_context', ['malformed', 'oversized', 'symlink'])
def test_invalid_early_failure_metadata_still_produces_a_broken_report(tmp_path, bad_context):
    source = tmp_path / 'source'
    source.mkdir()
    target = source / 'workflow-status.json'
    if bad_context == 'symlink':
        outside = tmp_path / 'private.json'
        outside.write_text('{"detail":"NEVER_ATTACH_LINK_TARGET"}')
        target.symlink_to(outside)
    else:
        target.write_text('{' if bad_context == 'malformed' else 'x' * (CONTEXT_BYTES + 1))
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    assert result['audit']['counts'] == {'broken': 1}
    assert any('bounded safe status metadata' in reason for reason in result['audit']['infrastructure_findings'])
    output = tmp_path / 'output/allure-results'
    assert not list(output.glob('*-attachment.json'))


def test_invalid_or_future_source_timestamps_do_not_become_execution_boundaries():
    now = 1792058760000
    for value in (float('inf'), float('nan'), True, -1, 'not-a-date', '2026-10-15T10:00:00',
                  '2999-01-01T00:00:00Z'):
        assert context_boundaries({'run-origin.json': {'created_at': value}}, now) == (now, now, False)


def test_unscoped_performance_cannot_become_baseline(tmp_path):
    source = tmp_path / 'source'
    directory = native(source)
    (directory / 'sample-perf.json').write_text(json.dumps([
        {'id': 'sample', 'key': 'other.cpu.peak_temperature_c', 'value': 99, 'start': 1000, 'stop': 2000}]))
    with pytest.raises(ValueError, match='workload profile'):
        finish(source, tmp_path / 'output', suite='unit')
    assert not (tmp_path / 'output').exists()


def test_duplicate_sessions_do_not_silently_replace_test_results(tmp_path):
    source = tmp_path / 'source'
    native(source / 'job-a')
    native(source / 'job-b')
    with pytest.raises(ValueError, match='Duplicate native filename'):
        finish(source, tmp_path / 'output', suite='unit')
    assert not (tmp_path / 'output').exists()


def test_lost_native_result_cannot_leave_a_green_report(tmp_path):
    source = tmp_path / 'source'
    directory = native(source)
    metadata = json.loads((directory / 'fone-run.json').read_text())
    metadata.update(result_count=2, result_ids=['one', 'lost'])
    (directory / 'fone-run.json').write_text(json.dumps(metadata))
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit')
    assert result['audit']['counts'] == {'passed': 1, 'broken': 1}
    assert 'inventory' in result['audit']['infrastructure_findings'][0]
