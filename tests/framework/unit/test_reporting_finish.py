"""Native report aggregation must preserve outcomes and reject incomplete runs."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fone_testing.reporting.allure.finish import (
    CONTEXT_BYTES, coalesce_bookkeeping_containers, context_boundaries, empty_passed_container, finish,
)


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
    return SimpleNamespace(returncode=0)


def test_oversized_report_is_rebuilt_with_the_newer_half_of_the_history(tmp_path):
    source, earlier = tmp_path / 'source', tmp_path / 'history.jsonl'
    native(source)
    earlier.write_text(''.join('{"uuid":"launch-%d","timestamp":%d}\n' % (n, n) for n in range(1, 6)))
    seen = []

    def cramped(command, **kwargs):
        rows = Path(command[command.index('--history') + 1]).read_text().splitlines()
        seen.append(len(rows))
        return SimpleNamespace(returncode=3) if len(rows) > 1 else renderer(command, **kwargs)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=cramped):
        result = finish(source, tmp_path / 'output', suite='unit', history=earlier)
    assert seen == [5, 2, 1]
    assert result['audit']['history_launches_omitted_for_size'] == 4
    kept = (tmp_path / 'output/history/history.jsonl').read_text().splitlines()
    assert [json.loads(row)['uuid'] for row in kept] == ['launch-5', 'unit']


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


def test_final_run_diagnostics_are_compact_globals_and_full_tables_stay_in_evidence(tmp_path):
    source = tmp_path / 'source'
    native(source, status='failed', exit_code=1)
    diagnostics = source / 'diagnostics/report'
    diagnostics.mkdir(parents=True)
    (diagnostics / 'qualification-summary.json').write_text('{"status":"failed"}')
    (diagnostics / 'samples.csv').write_text('time,value\n0,1\n')
    (diagnostics / 'large-details.json').write_text(json.dumps({'details': 'x' * (300 * 1024)}))
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer) as render:
        result = finish(source, tmp_path / 'output', suite='nightly-linux', source_status='failure')
    assert '--diagnostics' in render.call_args.args[0]
    assert [row['name'] for row in result['audit']['diagnostic_attachments']] == ['qualification-summary.json']
    assert len(result['audit']['diagnostics_omitted_from_html']) == 2
    import zipfile
    with zipfile.ZipFile(tmp_path / 'output/report/evidence/run-evidence.zip') as archive:
        assert 'runner/diagnostics/report/samples.csv' in archive.namelist()
        assert 'runner/diagnostics/report/large-details.json' in archive.namelist()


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
    assert '--evidence' not in render.call_args.args[0]
    assert result['audit']['evidence']['delivery'] == 'external'
    with zipfile.ZipFile(tmp_path / 'output/report/evidence/run-evidence.zip') as archive:
        assert archive.read('runner/mcu-after-reboot-power-info.log') == b'BAT.level: 165%'
        assert json.loads(archive.read('native/one-result.json'))['status'] == 'failed'


@pytest.mark.parametrize('fixture', [
    {'status': 'failed'}, {'status': 'broken'}, {'status': 'skipped'}, {},
    {'status': 'passed', 'statusDetails': {'message': 'Setup warning'}},
    {'status': 'passed', 'steps': [{'name': 'Check board', 'status': 'passed'}]},
    {'status': 'passed', 'attachments': [{'source': 'evidence-attachment.txt'}]},
    {'status': 'passed', 'description': 'Diagnostic context'},
    {'status': 'passed', 'futureField': 'Keep new adapter evidence'},
])
def test_compaction_keeps_diagnostic_and_incomplete_fixtures(fixture):
    assert not empty_passed_container({'befores': [{'name': 'setup', **fixture}]})
    assert not empty_passed_container({'befores': [{'status': 'passed'}], 'afters': [fixture]})


def test_compaction_preserves_unknown_container_metadata_and_empty_groups():
    assert not empty_passed_container({'befores': [{'status': 'passed'}], 'description': 'Group context'})
    assert not empty_passed_container({'uuid': 'group', 'children': ['one']})


def test_full_nightly_evidence_fits_without_removing_results_or_diagnostics(tmp_path):
    import zipfile
    from fone_testing.reporting.evidence.archive import MAX_ENTRIES
    from fone_testing.reporting.evidence.sanitize import Sanitizer

    source = tmp_path / 'source'
    directory = native(source, status='failed', exit_code=1)
    fixture = {'name': 'dut', 'status': 'passed', 'start': 1000, 'stop': 2000}
    for index in range(MAX_ENTRIES):
        body = json.dumps({'uuid': str(index), 'children': ['one'], 'befores': [fixture]})
        (directory / f'{index}-container.json').write_text(body)
    retained = {'uuid': 'diagnostics', 'children': ['one'], 'befores': [
        {**fixture, 'attachments': [{'name': 'Health', 'source': 'health-attachment.txt', 'type': 'text/plain'}]}],
        'afters': [{'name': 'cleanup', 'status': 'broken', 'statusDetails': {'message': 'Cleanup failed'}}]}
    (directory / 'diagnostics-container.json').write_text(json.dumps(retained))
    (directory / 'health-attachment.txt').write_text('Keep hardware diagnostics')
    before = {path.name: path.read_bytes() for path in directory.iterdir()}

    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='nightly-linux', source_status='failure')

    assert result['audit']['counts'] == {'failed': 1}
    omitted = result['audit']['omitted_empty_passed_fixture_containers']
    assert omitted['files'] == MAX_ENTRIES and omitted['bytes'] > 0
    exported = tmp_path / 'output/allure-results'
    assert [path.name for path in exported.glob('*-container.json')] == ['diagnostics-container.json']
    expected = Sanitizer().clean_result(json.loads(before['one-result.json']))
    assert json.loads((exported / 'one-result.json').read_text()) == expected
    assert json.loads((exported / 'diagnostics-container.json').read_text()) == retained
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    with zipfile.ZipFile(tmp_path / 'output/report/evidence/run-evidence.zip') as archive:
        assert archive.read('native/health-attachment.txt') == b'Keep hardware diagnostics'
        assert json.loads(archive.read('native/one-result.json'))['status'] == 'failed'
        assert json.loads(archive.read('native/diagnostics-container.json')) == retained


def test_unfinished_finalizers_fit_without_losing_fixture_records_or_test_scope(tmp_path):
    from collections import Counter
    import zipfile
    from fone_testing.reporting.evidence.archive import MAX_ENTRIES
    from fone_testing.reporting.evidence.sanitize import Sanitizer

    source = tmp_path / 'source'
    directory = native(source, status='failed', exit_code=1)
    second = json.loads((directory / 'one-result.json').read_text())
    second.update(uuid='two', name='Other check', fullName='test_native.two',
                  historyId='two', testCaseId='two', status='passed')
    (directory / 'two-result.json').write_text(json.dumps(second))
    info = json.loads((directory / 'fone-run.json').read_text())
    info.update(result_count=2, result_ids=['one', 'two'])
    (directory / 'fone-run.json').write_text(json.dumps(info))
    for child, count in [('one', MAX_ENTRIES), ('two', 2)]:
        for index in range(count):
            uid = f'{child}-{index:04}'
            (directory / f'{uid}-container.json').write_text(json.dumps({
                'uuid': uid, 'children': [child], 'start': 1000, 'stop': 2000,
                'befores': [{'name': uid, 'status': 'passed', 'start': 1000, 'stop': 1001}],
                'afters': [{'name': uid + '::<lambda>', 'start': 2000}]}))
    diagnostics = {'uuid': 'diagnostics', 'children': ['one'], 'start': 1000, 'stop': 2000,
                   'befores': [{'name': 'setup', 'status': 'passed', 'start': 1000,
                                'attachments': [{'name': 'Health', 'source': 'health-attachment.txt',
                                                 'type': 'text/plain'}]}],
                   'afters': [{'name': 'cleanup', 'status': 'broken', 'start': 2000,
                               'statusDetails': {'message': 'Cleanup failed'}}]}
    (directory / 'diagnostics-container.json').write_text(json.dumps(diagnostics))
    (directory / 'health-attachment.txt').write_text('Diagnostic evidence')
    before = {path.name: path.read_bytes() for path in directory.iterdir()}

    def fixture_records(root):
        return Counter((tuple(sorted(record.get('children', []))), phase,
                        json.dumps(fixture, sort_keys=True))
                       for path in root.glob('*-container.json')
                       for record in [json.loads(path.read_text())]
                       for phase in ('befores', 'afters') for fixture in record.get(phase, []))

    original_fixtures = fixture_records(directory)
    with patch('fone_testing.reporting.allure.finish.subprocess.run', side_effect=renderer):
        result = finish(source, tmp_path / 'output', suite='nightly-linux', source_status='failure')
    exported = tmp_path / 'output/allure-results'
    assert result['audit']['counts'] == {'failed': 1, 'passed': 1}
    assert result['audit']['omitted_empty_passed_fixture_containers']['files'] == 0
    merged = result['audit']['coalesced_bookkeeping_containers']
    assert merged['files_removed'] == MAX_ENTRIES and len(merged['groups']) == 2
    assert sum(len(group['sources']) for group in merged['groups']) == MAX_ENTRIES + 2
    assert fixture_records(exported) == original_fixtures
    assert json.loads((exported / 'diagnostics-container.json').read_text()) == diagnostics
    for uid in ('one', 'two'):
        assert json.loads((exported / f'{uid}-result.json').read_text()) == (
            Sanitizer().clean_result(json.loads(before[f'{uid}-result.json'])))
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    with zipfile.ZipFile(tmp_path / 'output/report/evidence/run-evidence.zip') as archive:
        assert archive.read('native/health-attachment.txt') == b'Diagnostic evidence'


def test_shared_fixture_is_shown_once_beside_its_first_and_last_test(tmp_path):
    from fone_testing.reporting.allure.finish import single_out_shared_fixtures
    records = [{'uuid': name, 'start': start, 'stop': start + 5}
               for name, start in (('middle', 20), ('first', 10), ('last', 30))]
    session = {'uuid': 'session', 'children': ['middle', 'first', 'last'], 'start': 1, 'stop': 99,
               'befores': [{'name': 'nightly', 'status': 'passed', 'start': 1}],
               'afters': [{'name': 'nightly::1', 'start': 90, 'steps': [{'name': 'Collect evidence'}]}]}
    broken = {**session, 'uuid': 'broken', 'befores': [{'name': 'lab', 'status': 'broken', 'start': 1}]}
    single = {'uuid': 'single', 'children': ['first'], 'befores': session['befores']}
    for record in (session, broken, single):
        (tmp_path / (record['uuid'] + '-container.json')).write_text(json.dumps(record))
    outcome = single_out_shared_fixtures(tmp_path, records)
    assert outcome == {'containers': 1, 'moved': [{'uuid': 'session', 'children': 3,
                                                  'setup_shown_with': 'first', 'teardown_shown_with': 'last'}]}
    exported = [json.loads(path.read_text()) for path in sorted(tmp_path.glob('*-container.json'))]
    assert not (tmp_path / 'session-container.json').exists()
    shown = {(tuple(row['children']), phase): row[phase] for row in exported
             for phase in ('befores', 'afters') if row.get(phase) and row['uuid'] not in ('broken', 'single')}
    assert shown == {(('first',), 'befores'): session['befores'], (('last',), 'afters'): session['afters']}
    # A fixture that did not pass explains every test that used it, and stays on all of them.
    assert json.loads((tmp_path / 'broken-container.json').read_text()) == broken
    assert json.loads((tmp_path / 'single-container.json').read_text()) == single


def test_coalescing_keeps_unknown_metadata_and_unresolved_children_separate(tmp_path):
    base = {'children': ['one'], 'start': 1000, 'stop': 2000,
            'afters': [{'name': 'finalizer', 'start': 2000}]}
    records = {
        'first': base, 'second': base,
        'future-container': {**base, 'futureField': 'diagnostic context'},
        'future-fixture': {**base, 'afters': [{'name': 'finalizer', 'start': 2000, 'futureField': True}]},
        'unknown-child': {**base, 'children': ['not-a-collected-test']},
        'skipped': {**base, 'afters': [{'name': 'finalizer', 'status': 'skipped', 'start': 2000}]},
    }
    for uid, value in records.items():
        (tmp_path / f'{uid}-container.json').write_text(json.dumps({'uuid': uid, **value}))
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert coalesce_bookkeeping_containers(tmp_path, {'one'})['files_removed'] == 1
    for uid in ('future-container', 'future-fixture', 'unknown-child', 'skipped'):
        path = tmp_path / f'{uid}-container.json'
        assert path.read_bytes() == before[path.name]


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
