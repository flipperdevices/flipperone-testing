"""Step titles, replayed DUT journals and the journals the DUT helpers record."""
from contextlib import contextmanager
import io
import json
from types import SimpleNamespace

import pytest

from fone_testing.platforms.linux.scenarios import Scenarios
from fone_testing.runtime.component import JOURNAL_ROWS, Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step
from tests.framework.fakes.scenario_loader import load

_panel = load('_panel')
apps_unknown = load('apps_unknown')
apps_lifecycle = load('apps_lifecycle')
_profile_volume = load('_profile_volume')
profile_tools_lifecycle = load('profile_tools_lifecycle')


class Recorder:
    def __init__(self):
        self.titles, self.failed = [], []

    @contextmanager
    def step(self, title):
        self.titles.append(title)
        try:
            yield
        except BaseException:
            self.failed.append(title)
            raise


class Bus(Component):
    @step('Scan the MCU {bus} I2C bus')
    def scan(self, bus, checkpoint='before', *, password=None):
        return bus

    @step('Create temporary {security} access point {ssid} on {band}')
    def create(self, ssid, *, band='2ghz', security='wpa2', passphrase=''):
        return ssid


def component(cls=Bus):
    reporting = Recorder()
    return cls(SimpleNamespace(reporting=reporting)), reporting


def test_title_shows_only_the_parameters_it_names_including_defaults():
    device, reporting = component()
    assert device.scan('main', password='not-in-the-title') == 'main'
    assert device.create('FONE-1', band='5ghz', passphrase='secret-passphrase') == 'FONE-1'
    assert reporting.titles == ['Scan the MCU main I2C bus',
                                'Create temporary wpa2 access point FONE-1 on 5ghz']


def test_title_placeholder_refuses_objects_that_may_carry_credentials():
    device, reporting = component()
    with pytest.raises(TypeError, match="'bus' accepts text or a number only"):
        device.scan({'name': 'main', 'passphrase': 'secret'})
    assert reporting.titles == []


@pytest.mark.parametrize('title', ['Join {ap.ssid}', 'Join {aps[0]}', 'Join {ssid!r}', 'Join {ssid:>20}'])
def test_title_placeholder_is_a_plain_parameter_name(title):
    with pytest.raises(ValueError, match='plain parameter name'):
        step(title)


def test_title_placeholder_must_be_a_parameter_of_the_operation():
    with pytest.raises(ValueError, match="no parameter for step title placeholder 'band'"):
        @step('Scan {band}')
        def scan(bus, reporting):
            return bus


def test_operation_without_reporting_still_runs_and_validates_its_title():
    device = Bus(SimpleNamespace(reporting=None))
    assert device.scan('main') == 'main'
    with pytest.raises(TypeError):
        device.scan(None)


def test_helper_reports_through_its_explicit_reporting_argument():
    reporting = Recorder()

    @step('Compare {name} with its expectation')
    def compare(name, value, reporting):
        return value

    assert compare('kernel', 7, reporting) == 7
    assert reporting.titles == ['Compare kernel with its expectation']


def test_replay_shows_each_dut_action_and_never_replaces_the_operation_verdict():
    device, reporting = component(Component)
    device.replay([{'title': 'Install the app', 'status': 'passed', 'seconds': 1.5},
                   {'title': 'Launch the app', 'status': 'failed', 'error': 'RuntimeError: no window'},
                   {'title': 'Remove the app files', 'status': 'passed'}])
    assert reporting.titles == ['Install the app', 'Launch the app', 'Remove the app files']
    assert reporting.failed == ['Launch the app']


@pytest.mark.parametrize('journal', [None, 'steps', {'title': 'x'}, [None, 'x', {}, {'title': 7}, {'title': ''}]])
def test_replay_ignores_malformed_device_output(journal):
    device, reporting = component(Component)
    device.replay(journal)
    assert reporting.titles == []


def test_replay_bounds_the_size_of_device_output():
    device, reporting = component(Component)
    device.replay([{'title': 'x' * 5000, 'status': 'passed'}] * (JOURNAL_ROWS + 20))
    assert len(reporting.titles) == JOURNAL_ROWS
    assert all(len(title) == 300 for title in reporting.titles)


def test_replay_without_reporting_is_silent():
    Component(SimpleNamespace(reporting=None)).replay([{'title': 'Launch', 'status': 'failed'}])


@pytest.mark.parametrize('agent', [_panel, _profile_volume])
def test_dut_helper_journal_records_outcome_and_keeps_the_scenario_error(agent):
    agent.JOURNAL.clear()
    with agent.step('Create the fixture'):
        pass
    with pytest.raises(RuntimeError, match='no window'):
        with agent.step('Launch the app'):
            raise RuntimeError('no window ' + 'x' * 1000)
    assert [(row['title'], row['status']) for row in agent.JOURNAL] == [
        ('Create the fixture', 'passed'), ('Launch the app', 'failed')]
    assert agent.JOURNAL[1]['error'].startswith('RuntimeError: no window') and len(agent.JOURNAL[1]['error']) == 300
    assert all(row['seconds'] >= 0 for row in agent.JOURNAL)
    agent.JOURNAL.clear()


def test_application_helper_returns_the_journal_of_the_requested_scenario(monkeypatch, capsys):
    _panel.JOURNAL.append({'title': 'A previous scenario', 'status': 'passed'})
    monkeypatch.setattr(_panel.sys, 'stdin', io.StringIO(json.dumps({'port': 8899})))
    answers = iter([{'installed': []}, {'ok': False, 'said': 'no such app'},
                    {'ok': False, 'said': 'no such app'}, {'installed': []}])
    monkeypatch.setattr(_panel.Panel, 'request', lambda self, path, body=None, **_: next(answers))
    assert _panel.serve(['run'], apps_unknown.scenario, ('port',)) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'passed' and reply['value']['inventory_unchanged'] is True
    assert [(row['title'], row['status']) for row in reply['steps']] == [
        ('List the installed apps through the app manager', 'passed'),
        ('Request run and uninstall of an app key that does not exist', 'passed'),
        ('List the installed apps again', 'passed')]


def test_failed_profile_helper_still_returns_the_actions_it_completed(monkeypatch, capsys):
    def scenario():
        with _profile_volume.step('Create a profile from the golden stock with create-profile'):
            pass
        with _profile_volume.step('Rename the profile with rename-profile and read its boot entries'):
            raise RuntimeError('rename-profile failed (1)')
    monkeypatch.setattr(profile_tools_lifecycle, 'profile_lifecycle', scenario)
    monkeypatch.setattr(_profile_volume.sys, 'stdin', io.StringIO('{}'))
    assert _profile_volume.serve(['run'], profile_tools_lifecycle.scenario, ()) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'failed' and reply['error'] == 'rename-profile failed (1)'
    assert [row['status'] for row in reply['steps']] == ['passed', 'failed']


def test_scenario_operation_replays_the_helper_journal_under_its_named_step(tmp_path):
    from fone_testing.domains.applications.operations import SCENARIOS, Applications
    reporting = Recorder()
    reporting.attach_json = lambda name, value: None
    steps = [
        {'title': 'Install Hello World through the app manager and verify its SHA-256 and size', 'status': 'passed'},
        {'title': 'Launch Hello World and wait for its focused window', 'status': 'failed',
         'error': 'RuntimeError: App Manager rejected Hello World launch'}]
    reply = {'status': 'failed', 'value': None, 'error': 'App Manager rejected Hello World launch',
             'diagnostics': {}, 'steps': steps}
    shell = SimpleNamespace(
        upload=lambda *args, **kwargs: None,
        run=lambda argv, label, **kwargs: SimpleNamespace(
            returncode=1, stdout=(json.dumps(reply) + '\n').encode()) if 'python3' in argv else None)
    context = SimpleNamespace(reporting=reporting, remote='/var/tmp/fone', shell=shell, remaining=lambda cap: cap)
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    with pytest.raises(Failure, match='App Manager rejected Hello World launch'):
        Applications(context).observe('apps-lifecycle')
    # The runner's delivery and launch are one Command step of the transport, not a step of their own.
    assert reporting.titles == [
        SCENARIOS['apps-lifecycle'][1], 'Run the scenario on the DUT',
        'Install Hello World through the app manager and verify its SHA-256 and size',
        'Launch Hello World and wait for its focused window']
    assert reporting.failed[0] == 'Launch Hello World and wait for its focused window'
    with pytest.raises(ValueError, match='Unknown application scenario'):
        Applications(context).observe('apps-reinstall')


@pytest.mark.parametrize('cleanup_fails', [False, True])
def test_hello_close_timeout_retains_cleanup_failures(monkeypatch, capsys, cleanup_fails):
    from fone_testing.domains.applications.operations import Applications, HelloAppCloseTimeout

    def cleanup():
        if cleanup_fails:
            raise RuntimeError('cleanup failed')

    def scenario():
        failure = apps_lifecycle.HelloAppCloseTimeout('Close input did not terminate the hosted Hello World app')
        _panel.finish_cleanup(failure, cleanup)
        raise failure

    monkeypatch.setattr(apps_lifecycle, 'app_lifecycle', scenario)
    monkeypatch.setattr(_panel.sys, 'stdin', io.StringIO('{}'))
    returncode = _panel.serve(['run'], apps_lifecycle.scenario, ())
    stdout = capsys.readouterr().out.encode()
    shell = SimpleNamespace(
        upload=lambda *args, **kwargs: None,
        run=lambda argv, label, **kwargs: SimpleNamespace(
            returncode=returncode, stdout=stdout) if 'python3' in argv else None)
    context = SimpleNamespace(reporting=None, remote='/var/tmp/fone', shell=shell, remaining=lambda cap: cap)
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    with pytest.raises(Failure, match='Close input did not terminate') as error:
        Applications(context).observe('apps-lifecycle')
    assert type(error.value) is (Failure if cleanup_fails else HelloAppCloseTimeout)
