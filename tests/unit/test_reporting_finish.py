"""Native report aggregation must preserve outcomes and reject incomplete runs."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from reporting.finish import finish


def native(root, *, status='passed', exit_code=0):
    directory = root / 'allure-results'
    directory.mkdir(parents=True)
    (directory / 'one-result.json').write_text(json.dumps({
        'uuid': 'one', 'name': 'One atomic check', 'fullName': 'test_native.one',
        'historyId': 'one', 'testCaseId': 'one', 'status': status,
        'start': 1000, 'stop': 2000, 'labels': [], 'parameters': [], 'attachments': []}))
    (directory / 'fo-run.json').write_text(json.dumps({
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
    with patch('reporting.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit')
    assert result['audit']['counts'] == {'passed': 1}
    assert result['html'].is_file()
    assert len(list((tmp_path / 'output/allure-results').glob('*-result.json'))) == 1


@pytest.mark.parametrize('exit_code,source_status', [(2, 'success'), (0, 'failure')])
def test_execution_failure_cannot_leave_all_green_report(tmp_path, exit_code, source_status):
    source = tmp_path / 'source'
    native(source, exit_code=exit_code)
    with patch('reporting.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status=source_status)
    assert result['audit']['counts'] == {'passed': 1, 'broken': 1}
    assert result['audit']['infrastructure_findings']


def test_failed_native_case_is_not_counted_twice(tmp_path):
    source = tmp_path / 'source'
    native(source, status='failed', exit_code=1)
    with patch('reporting.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    assert result['audit']['counts'] == {'failed': 1}


def test_empty_early_failure_still_has_explicit_broken_report(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    with patch('reporting.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit', source_status='failure')
    assert result['audit']['counts'] == {'broken': 1}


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
    metadata = json.loads((directory / 'fo-run.json').read_text())
    metadata.update(result_count=2, result_ids=['one', 'lost'])
    (directory / 'fo-run.json').write_text(json.dumps(metadata))
    with patch('reporting.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='unit')
    assert result['audit']['counts'] == {'passed': 1, 'broken': 1}
    assert 'inventory' in result['audit']['infrastructure_findings'][0]
