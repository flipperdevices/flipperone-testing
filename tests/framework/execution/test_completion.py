"""Exercise the executor with small local cases, independently of the product catalog."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


CONFTST = '''
import json, os
from pathlib import Path
import pytest
pytest.register_assert_rewrite('fone_testing.pytest_plugin.profile', 'fone_testing.pytest_plugin.qualification')
from fone_testing.execution.profiles import Selection
from fone_testing.execution.qualification import Suite
import fone_testing.pytest_plugin.profile as profile
import fone_testing.pytest_plugin.qualification as qualification

pytest_plugins = ('fone_testing.pytest_plugin.reporting', 'fone_testing.pytest_plugin.fixtures',
                  'fone_testing.pytest_plugin.profile', 'fone_testing.pytest_plugin.qualification')
profile.PROJECT_ROOT = Path(__file__).parent
output = Path(os.environ['CHECK_OUTPUT'])
mode = os.environ['CHECK_MODE']

def event(name):
    with (output / 'events.jsonl').open('a') as stream:
        stream.write(json.dumps(name) + '\\n')

def pytest_configure(config):
    case = 'tests/preparation/test_cases.py::'
    config._fone_profile = (
        Selection('install-candidate', (case + 'test_prepare',), stop_on_failure=True),
        Selection('checks', (case + 'test_check', case + 'test_later')),
        Selection('removable-file-integrity', (case + 'test_sd',), optional_resources=('SD card',)),
        Selection('last', (case + 'test_last',)),
    )

class LocalSuite(Suite):
    def load_candidate(self):
        event('load')
        self.resources.reporting.attach_json('Executor fixture', {'synthetic': True, 'physical_hardware_used': False})

    def collect(self):
        event('collect')
        (output / 'probe-evidence.json').write_text(json.dumps({'faults': []}))
        if mode == 'late-fault':
            event('late-fault')
        self.finalized = True
        if mode == 'evidence-failed':
            self.results.append({'name': 'evidence', 'status': 'failed', 'seconds': 0,
                                 'error': 'Evidence unavailable'})
        self.save_summary()

    def save_summary(self):
        super().save_summary()
        path = self.resources.output / 'summary.json'
        path.write_text(json.dumps({**json.loads(path.read_text()), 'synthetic': True}))

qualification.Suite = LocalSuite
'''

CASES = '''
import allure, json, pytest, time
from conftest import event, mode, output
from fone_testing.pytest_plugin.resource_skips import UnavailableResource

pytestmark = pytest.mark.fone_support


def crash(key='new'):
    flag = output.parent / 'logs' / 'fone01' / 'crash_detected.flag'
    journal = flag.with_name('events.jsonl')
    fault = dict(lease='one', session='session', phase='job',
                 event_id=key, at='now', channel='mcu-log', text='[CRASH] Main')

    def publish(record):
        with journal.open('a') as stream:
            print(json.dumps(dict(record, event='fault')), file=stream)
        flag.write_text(json.dumps(record))

    publish(fault)
    if mode in ('mcu-crash-watchdog', 'mcu-crash-panic'):
        journal.replace(flag.with_name('events.jsonl.1'))
        channel = 'probe-cli' if mode == 'mcu-crash-watchdog' else 'cpu-console'
        publish(dict(fault, channel=channel, event_id='other', text=mode))


@pytest.fixture(autouse=True)
def cleanup(request):
    yield
    if mode in ('mcu-crash-teardown', 'mcu-crash-teardown-recovered') and request.node.originalname == 'test_check':
        crash()
    if mode == 'teardown-failed' and request.node.originalname == 'test_last':
        raise RuntimeError('Cleanup failed')

@allure.title('Prepare the executor fixture')
def test_prepare():
    event('prepare')
    if mode == 'mcu-crash-preparation':
        crash()
    assert mode != 'prepare-failed'

@allure.title('Run a local check')
def test_check():
    event('check')
    if mode in ('mcu-crash', 'mcu-crash-no-cli', 'mcu-crash-assertion', 'mcu-crash-recovered', 'mcu-crash-ssh',
                'mcu-crash-repeat', 'mcu-crash-stale-ack', 'mcu-crash-assertion-recovered',
                'mcu-crash-watchdog', 'mcu-crash-panic'):
        crash()
        assert not mode.startswith('mcu-crash-assertion'), 'original failure'
    if mode == 'interrupted':
        raise KeyboardInterrupt()
    if mode == 'skipped':
        pytest.skip('Mandatory check skipped')
    if mode == 'known-defect':
        pytest.xfail('Reported defect')
    assert mode != 'failed'

@allure.title('Run an independent later check')
def test_later():
    event('later')
    if mode == 'mcu-crash-repeat':
        crash('again')

@allure.title('Observe removable media')
def test_sd():
    event('sd')
    if mode == 'absent-sd':
        raise UnavailableResource('SD card', 'SD card is absent')

@allure.title('Run the final check')
def test_last(after_teardown, reporting):
    event('last')
    if mode == 'late-fault':
        def verify_final_evidence():
            event('final-check')
            (output / 'probe-evidence.json').write_text(json.dumps({
                'faults': [{'event': 'fault', 'text': 'Late console fault'}]}))
            with reporting.step('Verify the final console evidence'):
                time.sleep(.020)
                assert 'late-fault' not in (output / 'events.jsonl').read_text()
        after_teardown(verify_final_evidence)
'''


def run_profile(tmp_path, mode):
    project = tmp_path / 'project'
    support = project / 'tests/preparation'
    support.mkdir(parents=True)
    (project / 'conftest.py').write_text(CONFTST)
    (support / 'test_cases.py').write_text(CASES)
    output = tmp_path / 'results'
    command = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
               '--confcutdir', str(project), '--rootdir', str(project), '.', '--fone-profile', 'qualification',
               '--nightly-candidate-dir', str(project / 'candidate'),
               '--nightly-timeout-seconds', '60',
               '--nightly-output', str(output), '--alluredir', str(output / 'allure-results')]
    if mode == 'filtered':
        command += ['-k', 'not test_later']
    root = Path(__file__).resolve().parents[3]
    env = {**os.environ, 'CHECK_OUTPUT': str(output), 'CHECK_MODE': mode,
           'PYTHONPATH': os.pathsep.join([str(root / 'src'), str(root)]),
           'PYTHONDONTWRITEBYTECODE': '1',
           'FONE_REPORT_SUITE': 'synthetic-executor', 'GITHUB_RUN_ID': 'synthetic-local'}
    env.pop('ALLURE_TESTPLAN_PATH', None)
    if mode == 'testplan':
        plan = project / 'testplan.json'
        plan.write_text(json.dumps({'version': '1.0', 'tests': [
            {'selector': 'tests.preparation.test_cases#test_last'}]}))
        env['ALLURE_TESTPLAN_PATH'] = str(plan)
    result = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, timeout=30)
    return result, output


@pytest.mark.parametrize('mode,code', [
    ('passed', 0), ('failed', 1), ('teardown-failed', 1), ('prepare-failed', 1),
    ('filtered', 1), ('testplan', 1), ('interrupted', 2), ('skipped', 1),
    ('known-defect', 0), ('absent-sd', 0), ('evidence-failed', 1),
])
def test_qualification_completion_and_independent_cases(tmp_path, mode, code):
    result, output = run_profile(tmp_path, mode)
    assert result.returncode == code, result.stdout + result.stderr
    summary = json.loads((output / 'summary.json').read_text())
    native = json.loads((output / 'native-checks.json').read_text())
    metadata = json.loads((output / 'allure-results/fone-run.json').read_text())
    events = [json.loads(row) for row in (output / 'events.jsonl').read_text().splitlines()]
    assert summary['synthetic'] is True
    assert summary['status'] == ('passed' if code == 0 else 'failed')
    assert metadata['pytest_exit_code'] == code
    assert events[-1] == 'collect'
    planned = {nodeid for cases in native['plan'].values() for nodeid in cases}
    checks = {row['nodeid']: row for row in native['checks']}
    if code == 0:
        assert checks.keys() == planned
    if mode in ('prepare-failed', 'interrupted'):
        assert 'later' not in events
    else:
        assert 'last' in events
    if mode in ('filtered', 'testplan'):
        missing = planned - checks.keys()
        coverage = next(row for row in summary['phases'] if row['name'] == 'native-coverage')
        assert missing
        assert {nodeid for cases in coverage['incomplete'].values() for nodeid in cases} == missing
    if mode in ('filtered', 'testplan', 'evidence-failed'):
        assert all(row['status'] == 'passed' for row in checks.values())
    if mode == 'teardown-failed':
        assert next(row for key, row in checks.items() if '::test_last[' in key)['status'] == 'failed'
    if mode == 'absent-sd':
        skipped = next(row for row in checks.values() if row['status'] == 'skipped')
        assert skipped['unavailable_resource'] == 'SD card'


def test_a_late_fault_after_controller_collection_fails_the_same_native_case_and_summary(tmp_path):
    result, output = run_profile(tmp_path, 'late-fault')
    assert result.returncode == 1, result.stdout + result.stderr
    summary = json.loads((output / 'summary.json').read_text())
    assert summary['status'] == 'failed'
    assert next(row for row in summary['phases'] if row['name'] == 'last')['status'] == 'failed'
    native = json.loads((output / 'native-checks.json').read_text())
    assert next(row for row in native['checks'] if '::test_last[' in row['nodeid'])['status'] == 'failed'
    records = [json.loads(path.read_text()) for path in (output / 'allure-results').glob('*-result.json')]
    case = next(row for row in records if row['name'] == 'Run the final check')
    assert case['status'] == 'failed'
    step = next(row for row in case['steps'] if row['name'] == 'Verify the final console evidence')
    assert case['start'] <= step['start'] <= step['stop'] <= case['stop']
    events = [json.loads(line) for line in (output / 'events.jsonl').read_text().splitlines()]
    assert events.index('collect') < events.index('late-fault') < events.index('final-check')
    diagnostics = output / 'diagnostics/report'
    assert json.loads((diagnostics / 'qualification-summary.json').read_text())['status'] == 'failed'
    findings = json.loads((diagnostics / 'diagnostic-findings-and-missing-measurements.json').read_text())
    assert findings['diagnostics']['critical_console_faults'] == 1
    assert not any(attachment.get('name') == 'Qualification summary'
                   for record in records for attachment in record.get('attachments', []))


def managed_profile(tmp_path, monkeypatch, mode):
    place = tmp_path / 'logs' / 'fone01'
    place.mkdir(parents=True)
    (place / 'session.json').write_text(json.dumps(dict(id='session', lease='one', phase='job', place='fone01')))
    (place / 'events.jsonl').write_text(json.dumps(dict(event='session-start', phase='job')) + '\n')
    lease = tmp_path / 'lease.json'
    dut = dict(name='dut0', place='fone01', kind='probe', state='linux', usb={'dut': {}},
               uarts=dict.fromkeys(('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli')),
               network=dict(username='test', address='192.0.2.1'))
    lease.write_text(json.dumps(dict(lease='one', duts=[dut])))
    monkeypatch.setenv('FO_LEASE', str(lease))
    monkeypatch.setenv('FO_LOG_DIR', str(place.parent))
    monkeypatch.setenv('PATH', str(tmp_path))
    ssh = tmp_path / 'ssh'
    ssh.write_text(f'#!{sys.executable}\nraise SystemExit({255 if mode == "mcu-crash-ssh" else 0})\n')
    ssh.chmod(0o700)
    if mode == 'mcu-crash-before':
        (place / 'crash_detected.flag').write_text(json.dumps(dict(
            lease='one', session='session', phase='job', event_id='new',
            at='now', channel='mcu-log', text='[CRASH] Main')))
    if mode != 'mcu-crash-no-cli':
        cli = tmp_path / 'fo'
        cli.write_text(f'#!{sys.executable}\n' + """
import json, os, sys
from pathlib import Path
def entry(event_id):
    return dict(session='session', lease='one', fault=dict(event_id=event_id),
                symbols_verified_in_memory=True, decoded_exception='frame-' + event_id)
if sys.argv[1] == 'mcu-crash-reboot':
    mode = os.environ['CHECK_MODE']
    key = sys.argv[3]
    assert sys.argv[2] == 'dut0' and sys.argv[4] == '--report'
    session = Path(os.environ['FO_LOG_DIR']) / 'fone01' / 'session.json'
    current = json.loads(session.read_text())
    latest = json.loads(session.with_name('crash_detected.flag').read_text())
    if (current['phase'] != 'job' or current.get('ended') or current.get('recovered_mcu_event') == key
            or latest['session'] != current['id'] or latest['lease'] != current['lease']
            or latest['channel'] != 'mcu-log' or latest['event_id'] != key):
        sys.exit('No matching live MCU crash in this lease')
    if mode in ('mcu-crash', 'mcu-crash-teardown', 'mcu-crash-assertion', 'mcu-crash-preparation', 'mcu-crash-before'):
        sys.exit('DUT failed to reboot')
    with session.with_name('events.jsonl').open('a') as stream:
        print(json.dumps(dict(event='mcu-crash-recovered', event_id=key)), file=stream)
    session.write_text(json.dumps({**current, 'recovered_mcu_event': 'old' if mode == 'mcu-crash-stale-ack' else key}))
    state = 'linux' if mode in ('mcu-crash-ssh', 'mcu-crash-recovered') else 'mcu'
    Path(sys.argv[5]).write_text(json.dumps(dict(ok=True,report=dict(ok=True,state=state,event_id=key))))
    sys.exit(0)
assert sys.argv[1:4] == ['mcu-crash-report', 'dut0', '--report']
Path(sys.argv[4]).write_text(json.dumps(dict(report=dict(crashes=[entry('old'), entry('new'), entry('again')]))))
""")
        cli.chmod(0o700)
    return run_profile(tmp_path, mode)


def failed_crash_case(output, title):
    results = output / 'allure-results'
    records = [json.loads(p.read_text()) for p in results.glob('*-result.json')]
    case = next(row for row in records if row['name'] == title)
    assert case['status'] == 'failed', case
    attached = {a['name']: (results / a['source']).read_text() for a in case['attachments']}
    assert json.loads(attached['MCU crash'])['fault']['event_id'] == 'new'
    return records, attached


@pytest.mark.parametrize('mode', ['mcu-crash', 'mcu-crash-teardown', 'mcu-crash-no-cli', 'mcu-crash-assertion',
                                  'mcu-crash-preparation', 'mcu-crash-before', 'mcu-crash-recovered',
                                  'mcu-crash-repeat', 'mcu-crash-stale-ack', 'mcu-crash-assertion-recovered',
                                  'mcu-crash-teardown-recovered'])
def test_mcu_crash_fails_current_case_and_preserves_collection(tmp_path, monkeypatch, mode):
    result, output = managed_profile(tmp_path, monkeypatch, mode)
    assert result.returncode == 1, result.stdout + result.stderr
    events = (output / 'events.jsonl').read_text()
    recovered = mode.endswith('-recovered') or mode == 'mcu-crash-repeat'
    assert ('later' in events) == recovered and 'collect' in events
    assert json.loads((output / 'summary.json').read_text())['status'] == 'failed'
    checks = json.loads((output / 'native-checks.json').read_text())['checks']
    preparation = mode in ('mcu-crash-preparation', 'mcu-crash-before')
    expected = '::test_prepare[' if preparation else '::test_check['
    assert next(row for row in checks if expected in row['nodeid'])['status'] == 'failed'
    if recovered:
        assert checks[-1]['status'] == 'passed' and 'last' in events
    if mode == 'mcu-crash-before':
        assert 'prepare' not in events
    title = 'Prepare the executor fixture' if preparation else 'Run a local check'
    records, attached = failed_crash_case(output, title)
    if mode != 'mcu-crash-no-cli':
        assert attached['MCU crash diagnostics'] == 'frame-new'
        assert json.loads(attached['MCU crash capture'])['fault']['event_id'] == 'new'
    if recovered:
        assert json.loads(attached['MCU crash recovery'])['ok']
        later = next(row for row in records if row['name'] == 'Run an independent later check')
        assert later['status'] == ('failed' if mode == 'mcu-crash-repeat' else 'passed')
    else:
        assert not json.loads(attached['MCU crash recovery'])['ok']
    if mode.startswith('mcu-crash-assertion'):
        assert 'original failure' in result.stdout
    if mode == 'mcu-crash-repeat':
        journal = tmp_path / 'logs' / 'fone01' / 'events.jsonl'
        rows = [json.loads(line) for line in journal.read_text().splitlines()]
        assert [(r['event'], r['event_id']) for r in rows if 'event_id' in r] == [
            ('fault', 'new'), ('mcu-crash-recovered', 'new'),
            ('fault', 'again'), ('mcu-crash-recovered', 'again')]


@pytest.mark.parametrize('mode', ['mcu-crash-ssh', 'mcu-crash-recovered', 'failed',
                                  'mcu-crash-watchdog', 'mcu-crash-panic'])
def test_mcu_units_reuse_after_failed_system_case(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace
    from fone_testing.execution.qualification import Suite
    from fone_testing.runtime.artifacts import write_json
    from tests.preparation.candidate import CandidatePreparation

    prepared = tmp_path / 'results'
    linux = dict(BUILD_ID='build', kernel='kernel', profile='desktop')
    candidate = dict(mcu=dict(sha256='digest', expect=dict(version='test')))
    write_json(tmp_path / 'candidate.json', candidate)
    write_json(prepared / 'lease-summary.json', dict(lease='one'))
    write_json(prepared / 'initial.json', dict(report=dict(versions=dict(linux=linux))))
    write_json(prepared / 'prepared.json', dict(ok=True, report=dict(
        ok=True, state='linux', manifest=candidate, versions=dict(linux=linux, mcu=dict(version='test')),
        steps=[dict(name='flash-mcu', result=dict(verified=True, sha256='digest'))])))
    result, output = managed_profile(tmp_path, monkeypatch, mode)
    assert result.returncode == 1, result.stdout + result.stderr
    checks = json.loads((output / 'native-checks.json').read_text())['checks']
    assert next(row for row in checks if '::test_check[' in row['nodeid'])['status'] == 'failed'
    place = tmp_path / 'logs' / 'fone01'
    session = json.loads((place / 'session.json').read_text())
    overwritten = mode in ('mcu-crash-watchdog', 'mcu-crash-panic')
    if overwritten:
        assert 'recovered_mcu_event' not in session
        assert not any('mcu-crash-recovered' in path.read_text() for path in place.glob('events.jsonl*'))
        assert 'No matching live MCU crash' in (output / 'mcu-crash-reboot.log').read_text()
        assert 'later' not in (output / 'events.jsonl').read_text()
        _, attached = failed_crash_case(output, 'Run a local check')
        assert not json.loads(attached['MCU crash recovery'])['ok']
    elif mode != 'failed':
        assert session['recovered_mcu_event'] == 'new'
        assert (output / 'ssh-after-mcu-crash.log').is_file()

    github_output = tmp_path / 'github-output'
    github_output.touch()
    root = Path(__file__).resolve().parents[3]
    gate = subprocess.run([sys.executable, str(root / 'tools/check_mcu_preparation.py'),
                           '--candidate-dir', tmp_path, '--prepared-dir', output],
                          env={**os.environ, 'PYTHONPATH': str(root / 'src'), 'GITHUB_OUTPUT': str(github_output)},
                          capture_output=True, text=True, timeout=10)
    units = Suite(SimpleNamespace(output=tmp_path / 'units', started_at=None, timeout_seconds=60,
                                  profile='qualification-mcu-units'))
    units.candidate = candidate
    preparation = CandidatePreparation(units)
    if overwritten or mode == 'mcu-crash-ssh':
        assert gate.returncode == 1 and 'MCU units blocked' in gate.stderr
        assert not github_output.read_text()
        with pytest.raises(FileNotFoundError, match='lease-summary.json'):
            preparation.reuse_preparation(output)
        assert units.resources.network is None
    else:
        assert gate.returncode == 0, gate.stderr
        assert github_output.read_text() == 'ready=true\n'
        preparation.reuse_preparation(output)
        assert units.resources.network['address'] == '192.0.2.1'
