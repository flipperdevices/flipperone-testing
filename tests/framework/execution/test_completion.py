"""Exercise the executor with small local cases, independently of the product catalog."""
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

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

@pytest.fixture(autouse=True)
def cleanup(request):
    if ((mode == 'quarantined' and request.node.originalname in ('test_later', 'test_sd', 'test_last'))
            or (mode == 'prepare-failed' and request.node.originalname != 'test_prepare')):
        event('unexpected setup')
    yield
    if mode == 'teardown-failed' and request.node.originalname == 'test_last':
        raise RuntimeError('Cleanup failed')

@allure.title('Prepare the executor fixture')
def test_prepare():
    event('prepare')
    assert mode != 'prepare-failed'

@allure.title('Run a local check')
def test_check(suite):
    event('check')
    if mode == 'quarantined':
        suite.resources.quarantined = 'Cleanup failed password=synthetic-value'
        raise RuntimeError('Unconfirmed cleanup')
    if mode == 'interrupted':
        raise KeyboardInterrupt()
    if mode == 'terminated':
        import signal
        signal.raise_signal(signal.SIGTERM)
    if mode == 'skipped':
        pytest.skip('Mandatory check skipped')
    if mode == 'known-defect':
        pytest.xfail('Reported defect')
    assert mode != 'failed'

@allure.title('Run an independent later check')
def test_later():
    event('later')

@allure.title('Observe removable media')
def test_sd():
    event('sd')
    if mode == 'absent-sd':
        raise UnavailableResource('SD card', 'SD card is absent')

@allure.title('Run the final check')
def test_last(after_teardown, reporting, suite):
    event('last')
    if mode == 'quarantined-last':
        def failed_recovery():
            suite.resources.quarantined = 'Recovery failed password=synthetic-value'
        after_teardown(failed_recovery)
        pytest.xfail('Reported defect')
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
               '--confcutdir', str(project), '.', '--fone-profile', 'qualification',
               '--nightly-candidate-dir', str(project / 'candidate'),
               '--nightly-timeout-seconds', '60',
               '--nightly-output', str(output), '--alluredir', str(output / 'allure-results')]
    if mode == 'quarantined':
        command += ['-rs', '--junitxml', str(output / 'pytest.xml')]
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
    ('passed', 0), ('failed', 1), ('teardown-failed', 1), ('prepare-failed', 1), ('quarantined', 1),
    ('filtered', 1), ('testplan', 1), ('interrupted', 2), ('terminated', 1), ('skipped', 1),
    ('known-defect', 0), ('absent-sd', 0), ('evidence-failed', 1), ('quarantined-last', 1),
])
def test_qualification_completion_and_independent_cases(tmp_path, mode, code):
    result, output = run_profile(tmp_path, mode)
    assert result.returncode == code, result.stdout + result.stderr
    summary = json.loads((output / 'summary.json').read_text())
    native = json.loads((output / 'native-checks.json').read_text())
    metadata = json.loads((output / 'allure-results/fone-run.json').read_text())
    events = [json.loads(row) for row in (output / 'events.jsonl').read_text().splitlines()]
    assert summary['synthetic'] is True
    if mode in ('interrupted', 'terminated', 'quarantined', 'quarantined-last', 'prepare-failed'):
        assert summary['handover_ready'] is False
    elif mode in ('passed', 'failed'):
        assert summary['handover_ready'] is True
    assert summary['status'] == ('passed' if code == 0 else 'failed')
    assert metadata['pytest_exit_code'] == code
    assert events[-1] == 'collect'
    planned = {nodeid for cases in native['plan'].values() for nodeid in cases}
    checks = {row['nodeid']: row for row in native['checks']}
    if code == 0:
        assert checks.keys() == planned
    if mode in ('prepare-failed', 'quarantined'):
        ran = ['prepare'] if mode == 'prepare-failed' else ['prepare', 'check']
        assert events == ['load', *ran, 'collect']
        assert checks.keys() == planned
        reason = 'Required preparation failed' if mode == 'prepare-failed' else 'Cleanup failed password=[redacted]'
        remaining = native['checks'][len(ran):]
        assert all(row['status'] == 'skipped' and reason in row['skip_reason'] for row in remaining)
        records = [json.loads(p.read_text()) for p in (output / 'allure-results').glob('*-result.json')]
        skipped = [r for r in records if r['status'] == 'skipped']
        assert len(skipped) == len(remaining)
        assert all(reason in r['statusDetails']['message'] for r in skipped)
        if mode == 'quarantined':
            skips = ET.parse(output / 'pytest.xml').findall('.//skipped')
            assert len(skips) == len(remaining)
            assert all(reason in skip.attrib['message'] for skip in skips)
            assert any(line.startswith('SKIPPED') and reason in line for line in result.stdout.splitlines())
    elif mode in ('interrupted', 'terminated'):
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
    if mode == 'quarantined-last':
        assert native['checks'][-1]['status'] == 'xfailed'
        failures = ET.parse(output / 'nightly.xml').findall('.//failure')
        assert len(failures) == 1
        assert 'Recovery failed password=[redacted]' in failures[0].attrib['message']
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
