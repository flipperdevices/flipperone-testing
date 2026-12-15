"""Native adapter contracts: local subprocesses and synthetic leases only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from fone_testing.reporting.evidence.sanitize import Sanitizer


REPO = Path(__file__).resolve().parents[3]


def run_pytest(tmp_path, source, *, run_id='10', checkpoint='before', suite='synthetic', wrapper=False,
               full_profile=False, testplan=None):
    if importlib.util.find_spec('allure_pytest') is None:
        pytest.skip('Install requirements-test.txt to run the native adapter integration tests')
    directory = tmp_path / ('run-' + run_id + '-' + checkpoint)
    directory.mkdir()
    (directory / 'conftest.py').write_text('pytest_plugins = ["fone_testing.pytest_plugin.reporting"]\n')
    (directory / 'test_sample.py').write_text(source)
    lease = directory / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'network': {'password': 'synthetic-private-value'}}]}))
    pytest_args = ['-q', str(directory / 'test_sample.py'), '--junitxml', str(directory / 'junit.xml'), '--fone-checkpoint', checkpoint,
                   '--fone-workload-profile', 'cpu120']
    if wrapper:
        command = [sys.executable, '-m', 'fone_testing.reporting.allure.run', '--suite', suite, '--no-html',
                   '--results', str(directory / 'results')]
        if full_profile:
            command += ['--full-profile']
        command += ['--', *pytest_args]
        results = directory / 'results/allure-results'
    else:
        command = [sys.executable, '-m', 'pytest', *pytest_args, '--alluredir', str(directory / 'results')]
        results = directory / 'results'
    # Name this checkout's package explicitly: an editable install of another
    # checkout would otherwise be the code the child process tests.
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join([str(REPO / 'src'), str(REPO)]), 'FO_LEASE': str(lease),
           'GITHUB_RUN_ID': run_id, 'FO_SUITE': 'linux' if wrapper else suite,
           'FONE_REPORT_SUITE': suite, 'FONE_TEST_STDOUT': 'RAW_UART_MUST_NOT_BE_CAPTURED'}
    if testplan is not None:
        plan = directory / 'testplan.json'
        plan.write_text(json.dumps(testplan), encoding='utf-8')
        env['ALLURE_TESTPLAN_PATH'] = str(plan)
    result = subprocess.run(command, cwd=directory, capture_output=True, text=True, env=env, timeout=30)
    records = [json.loads(p.read_text()) for p in results.glob('*-result.json')]
    return result, results, records


@pytest.mark.parametrize('offsets', [False, True])
def test_dut_journal_keeps_measured_step_durations_in_native_allure(tmp_path, offsets):
    result, directory, records = run_pytest(tmp_path, '''
import time
from fone_testing.reporting.journal import replay_journal

def test_observed_steps(reporting):
    with reporting.step('Observed helper invocation'):
        started = time.time()
        time.sleep(.060)
        finished = time.time()
        rows = [
            {'title': 'Install', 'status': 'passed', 'seconds': .012},
            {'title': 'Launch', 'status': 'failed', 'seconds': .020, 'error': 'No window'},
        ]
        if OFFSETS:
            rows[0]['offset_seconds'], rows[1]['offset_seconds'] = .005, .030
        replay_journal(reporting, rows, execution={'started_at': started, 'finished_at': finished})
'''.replace('OFFSETS', repr(offsets)))
    assert result.returncode == 0, result.stdout + result.stderr
    case = records[0]
    parent = case['steps'][0]
    install, launch = parent['steps']
    assert install['stop'] - install['start'] == 12
    assert launch['stop'] - launch['start'] == 20
    assert launch['start'] - install['start'] == (25 if offsets else 12)
    assert parent['start'] <= install['start'] <= install['stop'] <= launch['start'] <= launch['stop'] <= parent['stop']
    assert install['status'] == 'passed' and launch['status'] == 'broken'
    assert case['status'] == 'passed'


def test_native_adapter_preserves_assertion_and_setup_failures_without_capture(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
import json, os, pytest
@pytest.fixture
def broken():
    raise RuntimeError(json.load(open(os.environ['FO_LEASE']))['duts'][0]['network']['password'])
@pytest.mark.fone_identity('stable.setup', testops_id=123)
def test_setup_failure(broken):
    assert False
@pytest.mark.fone_identity('stable.assertion', testops_id=124)
def test_assertion_failure(reporting):
    value = json.load(open(os.environ['FO_LEASE']))['duts'][0]['network']['password']
    print(os.environ['FONE_TEST_STDOUT'] + value)
    reporting.attach_json('Selected state', {'password': value, 'state': 'linux'})
    with reporting.step('Check selected state'):
        assert value == 'unexpected', value
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert {record['status'] for record in records} == {'broken', 'failed'}
    from allure_commons.types import LabelType
    assert {record['testCaseId'] for record in records} == {'stable.setup', 'stable.assertion'}
    assert {label['value'] for record in records for label in record['labels']
            if label['name'] == LabelType.ID} == {'123', '124'}
    body = '\n'.join(path.read_text() for path in directory.iterdir())
    assert 'synthetic-private-value' not in body
    assert 'RAW_UART_MUST_NOT_BE_CAPTURED' not in body
    assert not any(attachment['name'] in ('stdout', 'stderr', 'log')
                   for record in records for attachment in record.get('attachments', []))
    metadata = json.loads((directory / 'fone-run.json').read_text())
    assert metadata['pytest_exit_code'] == 1
    assert metadata['counts'] == {'passed': 0, 'failed': 1, 'skipped': 0, 'errors': 1}
    assert metadata['sanitization']['status'] == 'passed'
    assert metadata['result_ids'] == sorted(record['uuid'] for record in records)
    assert metadata['result_count'] == len(records) == 2


def test_registered_console_password_is_scrubbed_from_traceback_arguments_and_junit(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
import json, os
def fail_with_network(network):
    raise RuntimeError('synthetic console discovery failure')
def test_console_failure(reporting):
    network = json.load(open(os.environ['FO_LEASE']))['duts'][0]['network']
    reporting.register_secret(network['password'])
    fail_with_network(network)
''')
    assert result.returncode == 1
    assert 'synthetic console discovery failure' in result.stdout
    assert 'synthetic-private-value' not in result.stdout + result.stderr
    assert 'synthetic-private-value' not in (directory.parent / 'junit.xml').read_text()
    assert 'synthetic-private-value' not in json.dumps(records)


def test_native_identity_survives_rename_and_run_change_but_keeps_checkpoint(tmp_path):
    from allure_commons.types import LabelType
    source = '''
import pytest
@pytest.mark.fone_identity('stable.health', testops_id=123)
def FUNCTION(reporting):
    reporting.attach_text('Health', 'healthy')
'''
    ids = []
    names = []
    for run_id, checkpoint, name in [('10', 'before', 'test_check'),
                                    ('11', 'before', 'test_renamed'),
                                    ('12', 'after-reboot', 'test_renamed')]:
        result, _, records = run_pytest(tmp_path, source.replace('FUNCTION', name),
                                       run_id=run_id, checkpoint=checkpoint)
        assert result.returncode == 0, result.stdout + result.stderr
        ids.append(records[0]['historyId'])
        names.append(records[0]['fullName'])
        assert records[0]['testCaseId'] == 'stable.health'
        assert {'name': LabelType.ID, 'value': '123'} in records[0]['labels']
    assert names[0] != names[1]
    assert ids[0] == ids[1]
    assert ids[0] != ids[2]


def test_profile_history_uses_role_and_displays_shipped_name(tmp_path):
    from fone_testing.sdk import Profile
    result, _, records = run_pytest(tmp_path, '''
import pytest
from fone_testing.sdk import Profile

@pytest.mark.parametrize('kind', [Profile.DESKTOP, Profile.BASE, 'ordinary'])
def test_boot(kind):
    pass
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert len({record['historyId'] for record in records}) == 3
    cases = {}
    for record in records:
        params = {p['name']: p for p in record['parameters']}
        cases[params['case_id']['value']] = record, params['kind']
    assert not cases[repr('ordinary')][1].get('excluded')
    for role in (Profile.DESKTOP, Profile.BASE):
        record, kind = cases[repr(role.name)]
        assert kind['value'] == repr(role.value)
        assert kind['excluded'] is True
        kind['value'] = repr('renamed')
        assert Sanitizer().clean_result(record, history_name=record['fullName'])['historyId'] == record['historyId']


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
    assert os.environ['FONE_REPORT_SUITE'] == 'linux-smoke'
''', suite='linux-smoke', wrapper=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((directory / 'fone-run.json').read_text())['suite'] == 'linux-smoke'
    assert next(p['value'] for p in records[0]['parameters'] if p['name'] == 'suite') == "'linux-smoke'"
    labels = {(label['name'], label['value']) for label in records[0]['labels']}
    assert ('run_profile', 'linux-smoke') in labels
    assert ('suite', 'linux-smoke') in labels


@pytest.mark.parametrize('full_profile', [False, True])
def test_full_profile_does_not_let_a_testplan_hide_an_unselected_failure(tmp_path, full_profile):
    plan = {'version': '1.0', 'tests': [{'id': 123, 'selector': 'old_location#test_selected'}]}
    result, directory, records = run_pytest(tmp_path, '''
import os, pytest
@pytest.mark.fone_identity('stable.selected', testops_id=123)
def test_selected():
    pass
def test_unselected_failure():
    assert 'ALLURE_TESTPLAN_PATH' not in os.environ
    assert False, 'Intentional failure outside the selected plan'
''', wrapper=True, full_profile=full_profile, testplan=plan)
    assert result.returncode == (1 if full_profile else 0), result.stdout + result.stderr
    assert {record['name']: record['status'] for record in records} == (
        {'test_selected': 'passed', 'test_unselected_failure': 'failed'} if full_profile
        else {'test_selected': 'passed'})
    assert json.loads((directory.parents[1] / 'testplan.json').read_text()) == plan
    if full_profile:
        failure = next(record for record in records if record['status'] == 'failed')
        assert 'Intentional failure outside the selected plan' in failure['statusDetails']['message']


def test_repeated_sanitization_accepts_metadata_attachment_counts(tmp_path):
    result, directory, records = run_pytest(tmp_path, '''
def test_failure(reporting):
    reporting.attach_json('Selected measurements', {'temperature_c': 42})
    assert False, 'Intentional fixture failure'
''')
    assert result.returncode == 1, result.stdout + result.stderr
    info = json.loads((directory / 'fone-run.json').read_text())
    assert info['sanitization']['attachments'] == 1
    assert Sanitizer().sanitize_results(directory)['attachments'] == 1
    assert records[0]['status'] == 'failed'


def test_per_item_checkpoint_identity_is_recorded_before_fixture_setup(tmp_path):
    result, _, records = run_pytest(tmp_path, '''
import pytest
@pytest.mark.parametrize('checkpoint', ['before', 'after-stress'])
@pytest.mark.parametrize('_fone_profile_case', [0])
def test_checkpoint(checkpoint, _fone_profile_case):
    assert checkpoint
@pytest.mark.fone_checkpoint('after-reboot')
def test_marker():
    assert True
''')
    assert result.returncode == 0, result.stdout + result.stderr
    values = {p['value'] for record in records for p in record['parameters'] if p['name'] == 'checkpoint'}
    assert values == {"'before'", "'after-stress'", "'after-reboot'"}
    for record in records:
        names = [parameter['name'] for parameter in record['parameters']]
        assert '_fone_profile_case' not in names
        assert len(names) == len(set(names))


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
    metadata = json.loads((directory / 'fone-run.json').read_text())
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
    metadata = json.loads((directory / 'fone-run.json').read_text())
    assert metadata['pytest_exit_code'] == 2
    assert metadata['counts'] == {'passed': 1, 'failed': 0, 'skipped': 0, 'errors': 1}


def test_title_names_the_case_and_component_steps_remain_inside_it(tmp_path):
    proc, directory, records = run_pytest(tmp_path, '''
from types import SimpleNamespace
import allure
import pytest
from fone_testing.runtime.steps import step
from fone_testing.runtime.component import Component

class Device(Component):
    @step('Read component state')
    def read(self, passphrase):
        self.reporting.register_secret(passphrase)
        self.attach('Selected state', {'state': 'ready'})
        return 'ready'

@pytest.mark.parametrize('expected', ['ready', 'wrong'])
@allure.title('Verify the expected component state: {expected}')
def test_component(reporting, expected):
    device = Device(SimpleNamespace(reporting=reporting))
    assert device.read('fresh-private-passphrase') == expected
''')
    assert proc.returncode == 1
    assert {row['status'] for row in records} == {'passed', 'failed'}
    for row in records:
        assert row['name'].startswith('Verify the expected component state: ')
        assert len(row['steps']) == 1
        child = row['steps'][0]
        assert child['name'] == 'Read component state'
        assert child['status'] == 'passed'
        assert child['attachments'][0]['name'] == 'Selected state'
        assert 'fresh-private-passphrase' not in json.dumps(row)
        assert not child.get('parameters'), 'Arguments must not be captured automatically'
    assert all('fresh-private-passphrase' not in p.read_text() for p in directory.iterdir())


def test_case_metadata_survives_inheritance_parameters_and_fixture_failure(tmp_path):
    result, _, records = run_pytest(tmp_path, '''
import pytest
pytestmark = pytest.mark.fone_metadata(component='Wi-Fi', suite='Connectivity', level='Integration', test_type='Functional')

@pytest.fixture
def unavailable():
    raise RuntimeError('Synthetic fixture failure')

class SharedChecks:
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    def test_connection(self, band):
        assert band

    @pytest.mark.fone_metadata(suite='Recovery', test_type='Non-functional')
    def test_recovery(self, unavailable):
        pass

@pytest.mark.fone_metadata(primary_system='Network', systems=('CPU Linux', 'Network'),
                     release_lanes=('Nightly', 'Regression'))
class TestStandalone(SharedChecks):
    pass

class TestQualification(TestStandalone):
    pass
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert len(records) == 6
    assert {row['status'] for row in records} == {'passed', 'broken'}
    for row in records:
        labels = {(label['name'], label['value']) for label in row['labels']}
        assert {('component', 'Wi-Fi'), ('test_level', 'Integration'),
                ('primary_system', 'Network'), ('systems_involved', 'CPU Linux'),
                ('systems_involved', 'Network'), ('release_lane', 'Nightly'),
                ('release_lane', 'Regression'), ('execution', 'Automated'),
                ('run_profile', 'synthetic')} <= labels
        test_type = 'Non-functional' if row['name'] == 'test_recovery' else 'Functional'
        assert ('test_type', test_type) in labels
        assert ('parentSuite', test_type) in labels
        assert ('subSuite', 'Wi-Fi') in labels
        suite = 'Recovery' if row['name'] == 'test_recovery' else 'Connectivity'
        assert [label['value'] for label in row['labels'] if label['name'] == 'suite'] == [suite]
        assert not any(label['name'] == 'ALLURE_ID' for label in row['labels'])


@pytest.mark.parametrize('declaration,error', [
    ("component='Wi-Fi', suite='Connectivity'", 'fone_metadata requires: level'),
    ("component='Wi-Fi', suite='Connectivity', level='Unit'", 'Unknown level: Unit'),
    ("component='Wi-Fi', suite='Connectivity', level='Integration', test_type='functional'", 'Unknown test_type: functional'),
    ("'Wi-Fi'", 'fone_metadata accepts named fields only'),
    ("component='Wi-Fi', suite='Connectivity', level='Integration', lane='Nightly'", 'Unknown fone_metadata fields: lane'),
    ("component='Wi-Fi', suite='Connectivity', level='Integration', release_lanes='Nightly'", 'release_lanes must be'),
    ("component='Wi-Fi', suite='Connectivity', level='Integration', primary_system='Network', systems=('CPU Linux',)",
     'primary_system must also appear in systems'),
])
def test_invalid_case_metadata_stops_collection_before_fixtures(tmp_path, declaration, error):
    result, _, records = run_pytest(tmp_path, f'''
import pytest
@pytest.fixture(autouse=True)
def must_not_run():
    raise AssertionError('Fixture must not execute during invalid collection')
@pytest.mark.fone_metadata({declaration})
def test_invalid():
    pass
''')
    assert result.returncode == 4, result.stdout + result.stderr
    assert error in result.stderr
    assert 'Fixture must not execute' not in result.stdout + result.stderr
    assert records == []


@pytest.mark.parametrize('test_type', ['Functional', 'Non-functional'])
def test_type_grouping_preserves_native_case_and_history_ids(tmp_path, test_type):
    source = "def test_stable(): assert True"
    first, _, before = run_pytest(tmp_path, source, run_id='before')
    second, _, after = run_pytest(tmp_path,
        "import pytest\n@pytest.mark.fone_metadata(component='CPU', suite='Hardware', "
        f"level='Component', test_type={test_type!r})\n" + source, run_id='after')
    assert first.returncode == second.returncode == 0
    assert len(before) == len(after) == 1
    for field in ('fullName', 'testCaseId', 'historyId'):
        assert before[0][field] == after[0][field]


def test_commands_are_steps_with_parameters_not_attachment_files(tmp_path):
    proc, directory, records = run_pytest(tmp_path, '''
import sys
from types import SimpleNamespace
import pytest
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure

@pytest.fixture
def ctx(tmp_path, reporting):
    context = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=300))
    context.resources.reporting = reporting
    context.resources.secrets.append('fresh-private-token')
    return context

def test_commands(ctx):
    ctx.resources.commands.run([sys.executable, '-c', 'print(1)'], 'print-one', timeout=20)
    ctx.resources.commands.run([sys.executable, '-c', 'raise SystemExit(3)'], 'tolerated', check=False)
    with pytest.raises(Failure):
        ctx.resources.commands.run([sys.executable, '-c', 'raise SystemExit(4)', 'fresh-private-token'], 'refused')
    with ctx.resources.commands.background([sys.executable, '-c', 'pass'], 'listener', 30) as process:
        process.wait()
''')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    [record] = records
    steps = {step['name']: step for step in record['steps']}
    assert list(steps) == ['Command print-one', 'Command tolerated', 'Command refused',
                           'Start background command listener']
    parameters = {name: {p['name']: p['value'] for p in step['parameters']} for name, step in steps.items()}
    assert parameters['Command print-one']['timeout_seconds'] == '20'
    assert parameters['Command print-one']['command'].endswith("-c 'print(1)'")
    assert parameters['Command print-one']['exit_code'] == '0'
    # A local command wraps nothing.
    assert 'via' not in parameters['Command print-one']
    assert parameters['Command tolerated']['exit_code'] == '3'
    assert steps['Command tolerated']['status'] == 'passed'
    assert parameters['Command refused']['exit_code'] == '4'
    assert steps['Command refused']['status'] == 'broken'
    assert 'exit_code' not in parameters['Start background command listener']
    assert not any(step.get('attachments') for step in record['steps'])
    assert not list(directory.glob('*-attachment*'))
    assert all('fresh-private-token' not in p.read_text() for p in directory.iterdir())


def test_wrapped_commands_show_what_runs_and_name_the_wrappers(tmp_path):
    proc, directory, records = run_pytest(tmp_path, '''
from types import SimpleNamespace
import pytest
from fone_testing.infrastructure.transports import commands
from fone_testing.runtime.context import RunContext

REPLY = b'{"status": "pass", "devices": {}, "diagnostics": {}}\\n'

@pytest.fixture
def ctx(tmp_path, reporting, monkeypatch):
    context = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=300))
    context.resources.reporting = reporting
    context.resources.network = {'address': '192.0.2.10', 'username': 'fone', 'password': 'fresh-ssh-password'}
    context.resources.remote = '/var/tmp/fone-run'
    context.argv = []
    def run(argv, **options):
        context.argv.append(argv)
        return SimpleNamespace(returncode=0, stdout=REPLY)
    monkeypatch.setattr(commands, 'run_process', run)
    return context

def test_commands(ctx):
    ctx.dut.linux.workloads.baseline()
    ctx.dut.linux.hardware.snapshot('before')
    ctx.resources.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                   'timeout', '--kill-after=75', '600', 'python3', ctx.resources.remote + '/profile-features-1.py'],
                  'profiles-1')
    # What runs is unchanged: the whole wrapper still goes to the DUT.
    assert ctx.argv[0][:2] == ['sshpass', '-e']
    assert ctx.argv[0][-1].startswith('sudo -n env PATH=/var/tmp/fone-run/tools/bin:')
    assert all('fresh-ssh-password' not in part for argv in ctx.argv for part in argv)
    # The command log keeps the complete line.
    log = (ctx.resources.output / 'dut-baseline.log').read_text()
    assert log.startswith('COMMAND sshpass -e ssh -o StrictHostKeyChecking=') and '--output' in log
''')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    [record] = records
    parameters = {}
    for step in record['steps']:
        for child in [step, *step.get('steps', [])]:
            for nested in [child, *child.get('steps', [])]:
                if nested['name'].startswith('Command '):
                    parameters[nested['name']] = {p['name']: p['value'] for p in nested['parameters']}
    assert parameters['Command dut-baseline']['command'] == 'dut_runner.py baseline'
    assert parameters['Command dut-baseline']['via'] == 'ssh fone@192.0.2.10, sudo, env PATH, python3'
    assert parameters['Command before-udev']['command'] == 'udevadm settle --timeout=30'
    assert parameters['Command before-udev']['via'] == 'ssh fone@192.0.2.10'
    # An agent sent as source is named, not repeated.
    assert parameters['Command before-inventory']['command'] == 'inventory.py'
    assert parameters['Command before-inventory']['via'] == 'ssh fone@192.0.2.10, sudo, python3 -c'
    assert parameters['Command profiles-1']['command'] == 'profile-features-1.py'
    assert parameters['Command profiles-1']['via'] == ('ssh fone@192.0.2.10, sudo, unshare --mount, timeout 600s, '
                                                       'python3')
    shown = json.dumps(parameters)
    for wrapper in ('sshpass', 'StrictHostKeyChecking', 'known_hosts', '--output', 'import json'):
        assert wrapper not in shown
    assert all('fresh-ssh-password' not in p.read_text() for p in directory.iterdir())


def test_matching_board_contract_needs_no_attachment(tmp_path):
    conftest = (REPO / 'tests/linux/conftest.py').read_text()
    source = conftest + '''

@pytest.fixture
def devices():
    return {'model': board.MODEL}

def test_board(engineering_board):
    pass
'''
    proc, directory, records = run_pytest(tmp_path, source)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not list(directory.glob('*-attachment*'))


def test_a_quoted_secret_never_reaches_the_report_and_every_log_opens_with_its_command(tmp_path):
    proc, directory, records = run_pytest(tmp_path, '''
import sys
from types import SimpleNamespace
import pytest
from fone_testing.runtime.context import RunContext

SECRET = "it's-console-PW"

@pytest.fixture
def ctx(tmp_path, reporting):
    context = RunContext(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=300))
    context.resources.reporting = reporting
    context.resources.secrets.append(SECRET)
    return context

def test_commands(ctx, tmp_path):
    ctx.resources.commands.run([sys.executable, '-c', 'pass', SECRET], 'typed')
    ctx.resources.commands.run([sys.executable, '-c', 'pass'], 'shown', shown=['type', SECRET], via=['fo uart cpu-console'])
    ctx.resources.commands.transfer([sys.executable, '-c', 'print("payload")', SECRET], 'copied')
    with ctx.resources.commands.background([sys.executable, '-c', 'print("served")', SECRET], 'listener', 30) as process:
        process.wait()
    for label, output in (('typed', ''), ('copied', 'payload'), ('listener', 'served')):
        log = (tmp_path / (label + '.log')).read_text()
        assert log.startswith('COMMAND ') and '[redacted]' in log.splitlines()[0], log
        assert output in log and 'console-PW' not in log
''')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    [record] = records
    parameters = {step['name']: {p['name']: p['value'] for p in step['parameters']} for step in record['steps']}
    assert parameters['Command shown']['command'] == "type '[redacted]'"
    assert parameters['Command copied']['exit_code'] == '0'
    assert all('console-PW' not in p.read_text() for p in directory.iterdir())
