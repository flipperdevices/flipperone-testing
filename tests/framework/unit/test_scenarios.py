"""The scenario runner without a device: delivery, refusal, request handling and its report step.

ScenarioShell answers the guard from the files the runner uploaded to it, as the DUT's
guard answers from its scenario directory. The request and label rules also run through
a local DUT (LocalShell, a real ``sh``), where the real ``Commands`` writes the log files
and report steps.
"""
from dataclasses import asdict
import json
import os
import re
import shutil
import stat
from types import SimpleNamespace

import pytest

from fone_testing.domains.applications.mediabox import MediaBoxSmoke
from fone_testing.domains.applications.operations import SCENARIOS as APPLICATIONS, Applications
from fone_testing.domains.networking.links.client import _listening as links_listening
from fone_testing.domains.networking.wifi.client import WifiClient
from fone_testing.domains.profiles.lifecycle import ProfileScenario
from fone_testing.domains.profiles.operations import Profiles
from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.infrastructure.transports.commands import unwrap
from fone_testing.platforms.linux import scenarios
from fone_testing.platforms.linux.scenarios import (OUTPUT_WRAPPER, RESULT_READ, SCENARIO_GUARD, Scenarios, closure,
                                                    scenario_file, scenario_reply)
from fone_testing.platforms.linux.tools import LAUNCH_GUARD, bundle_guard
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.redaction import REDACTED
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext as Suite
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, NotLaunched
from tests.framework.fakes.device_root import FakeRoot, write_interpreter
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import RecordingReporting, local_context, reported_text
from tests.framework.fakes.scenario_loader import load
from tests.framework.fakes.scenario_shell import BANNER, ScenarioShell, split_guarded, split_output
from tests.framework.fakes.wifi import FakeBroker, FakeStationDut
from tests.framework.fakes.workload_bundle import fake_bundle

REMOTE = '/var/tmp/fone-unit'
# A value that must reach the scenario's stdin and nothing else. Not a profile token, so
# the scenario refuses it before it touches the system.
CANARY = 'canary-request-5d1f0b'
REFUSED = {'status': 'failed', 'value': None, 'error': 'ValueError: Invalid profile scenario identity',
           'diagnostics': {}, 'steps': []}
# A DUT whose scenario passes with an empty value.
PASSING = {'status': 'passed', 'value': {}, 'error': None, 'diagnostics': {}, 'steps': []}


def passing(launch, input, label):
    return 0, json.dumps(PASSING).encode() + b'\n'


def unit_context(tmp_path, shell, secrets=()):
    return SimpleNamespace(remote=REMOTE, shell=shell, reporting=RecordingReporting(Sanitizer()), output=tmp_path,
                           secrets=list(secrets))


def local_runner(tmp_path):
    """A local DUT with the sudo shim and the interpreter fake first on PATH."""
    fake_root = FakeRoot(tmp_path / 'root')
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    ctx = local_context(tmp_path / 'output', tmp_path / 'var tmp' / 'fone run', shims, interpreter)
    ctx.output.mkdir(parents=True, exist_ok=True)
    return ctx


class FixedShell(ScenarioShell):
    """Answers each run from ``answers`` in turn, whatever its files: a DUT that disagrees with the host."""

    def __init__(self, *answers):
        super().__init__()
        self.answers = list(answers)

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        self.calls.append(SimpleNamespace(kind='run', argv=list(argv), label=label, input=input, options=options))
        if not self.answers:
            raise AssertionError('the runner called the DUT more often than the test answers')
        returncode, stdout = self.answers.pop(0)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=b'')


def test_exit_zero_with_empty_output_is_read_as_delivered(tmp_path):
    # Only 97 asks for a delivery; an empty reply is a failed command, not a missing file.
    shell = FixedShell((0, b''))
    with pytest.raises(Failure, match='^scenario-empty: the last line of output is not a JSON object$'):
        Scenarios(unit_context(tmp_path, shell)).run('profiles', 'live', {'kind': 'Desktop'}, args=('create',),
                                                     label='scenario-empty', timeout=60)
    assert shell.uploads() == []
    assert len(shell.runs()) == 1


def test_a_second_97_fails_naming_the_label(tmp_path):
    shell = FixedShell((97, b''), (97, b''))
    with pytest.raises(Failure) as failure:
        Scenarios(unit_context(tmp_path, shell)).run('user_update', 'preflight', {}, label='scenario-twice',
                                                     timeout=60)
    assert str(failure.value) == 'scenario-twice: the scenario files are still not verified on the DUT'
    # The guard refused both calls before the launch.
    assert type(failure.value) is NotLaunched
    # One delivery of the whole closure between the two runs, and no third run.
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'upload', 'upload', 'run']
    assert [call.options['path'] for call in shell.uploads()] == [
        f'{REMOTE}/scenarios/{path.name}' for path in closure('user_update')]


@pytest.mark.parametrize(('name', 'action', 'args'), [
    ('nonexistent', 'live', ()),
    ('__init__', 'live', ()),  # a file of the directory, but a leading underscore is never started
    ('_helper', 'live', ()),  # its file exists in the directory below
    ('Profiles', 'live', ()),
    ('profiles.py', 'live', ()),
    ('../profiles', 'live', ()),
    ('profiles', 'Live', ()),
    ('profiles', '-c', ()),
    ('profiles', 'live; reboot', ()),
    ('profiles', '', ()),
    ('profiles', 'live', ('create', '--force')),
    ('profiles', 'live', ('create', 'two words')),
    ('profiles', 'live', (7,)),
])
def test_unknown_or_malformed_names_fail_before_any_shell_call(tmp_path, monkeypatch, name, action, args):
    # A scenario directory that also holds a module with a leading underscore.
    root = tmp_path / 'scenarios'
    root.mkdir()
    for source in (scenario_file('profiles'), scenario_file('profiles').with_name('__init__.py')):
        shutil.copyfile(source, root / source.name)
    (root / '_helper.py').write_text('print("a helper is never started")\n')
    monkeypatch.setattr(scenarios, 'SCENARIOS_ROOT', root)
    shell = ScenarioShell()
    with pytest.raises(ValueError):
        Scenarios(unit_context(tmp_path, shell)).run(name, action, {}, args=args, label='scenario-name', timeout=60)
    assert shell.calls == []


def test_a_helper_module_is_never_started(tmp_path):
    # _panel.py is a real file of the directory and delivered with every product scenario.
    assert scenario_file('_panel').is_file()
    shell = ScenarioShell()
    runner = Scenarios(unit_context(tmp_path, shell))
    with pytest.raises(ValueError, match='invalid scenario word'):
        runner.run('_panel', 'run', {}, label='scenario-helper', timeout=60)
    with pytest.raises(ValueError, match='invalid scenario word'):
        runner.command('_panel', 'run')
    with pytest.raises(ValueError, match='invalid scenario word'):
        with runner.start('_panel', 'run', {}, label='scenario-helper', timeout=45, ready=listening,
                          ready_seconds=8):
            pass
    assert shell.calls == []


def test_user_update_brings_exactly_its_session_module_and_the_profile_helper():
    # _profile_volume.py replaced the profile family file in this closure; nothing else joins it.
    assert [path.name for path in closure('user_update')] == ['user_update.py', 'profiles.py', '_profile_volume.py']
    assert all(path.is_file() for path in closure('user_update'))


def test_the_runner_never_logs_attaches_or_stores_the_request(tmp_path):
    ctx = local_runner(tmp_path)
    calls = []
    real_run = ctx.commands.run

    def recording_run(argv, label, timeout=60, input=None, check=True, **options):
        calls.append(SimpleNamespace(argv=argv, input=input, options=options))
        return real_run(argv, label, timeout=timeout, input=input, check=check, **options)
    ctx.commands.run = recording_run
    request = {'token': CANARY, 'kind': 'Desktop'}
    # Delivered by the first call, verified by the second: both start the scenario.
    for _ in range(2):
        with pytest.raises(Failure) as failure:
            ctx.dut.scenarios.run('profiles', 'live', request, args=('create',), label='scenario-canary', timeout=60)
        assert str(failure.value) == 'scenario-canary: ValueError: Invalid profile scenario identity'
        assert failure.value.reply == REFUSED
    assert CANARY not in ctx.secrets  # nothing is masked: the request is simply never written
    starts = [call for call in calls if call.options['shown'] == ['profiles.py', 'live', 'create']]
    assert len(starts) == 3 and len(calls) == 4
    # The request travels on stdin and only there.
    assert {call.input for call in starts} == {json.dumps(request).encode()}
    assert not [call for call in calls if call not in starts and CANARY.encode() in (call.input or b'')]
    assert not [call for call in calls if CANARY in json.dumps([call.argv, call.options], default=str)]
    assert not [text for text in reported_text(ctx) if CANARY in text]
    # Nothing on the host, and no request file on the DUT.
    stored = [path for root in (ctx.output, tmp_path / 'var tmp') for path in root.rglob('*')
              if path.is_file() and CANARY.encode() in path.read_bytes()]
    assert stored == []


def test_delivery_reuses_the_call_label(tmp_path):
    shell = ScenarioShell(reply=passing)
    assert Scenarios(unit_context(tmp_path, shell)).run('user_update', 'preflight', {}, label='scenario-label',
                                                        timeout=60) == PASSING
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'upload', 'upload', 'run']
    assert {call.label for call in shell.calls} == {'scenario-label'}

    # On a local DUT: every step is the call's, and its log is the only file.
    ctx = local_runner(tmp_path / 'local')
    # The real scenario refuses a request without a token.
    with pytest.raises(Failure, match='^scenario-label: '):
        ctx.dut.scenarios.run('user_update', 'preflight', {'kind': 'Desktop'}, label='scenario-label', timeout=60)
    titles = [json.loads(text) for text in reported_text(ctx)]
    titles = [title for title in titles if isinstance(title, str)]
    assert titles == ['Command scenario-label'] * 5
    assert sorted(path.name for path in ctx.output.rglob('*')) == ['scenario-label.log']


@pytest.mark.parametrize('check', [True, False])
def test_output_that_is_no_envelope_raises_without_its_text(tmp_path, check):
    # Every reply goes through the parser, also for a caller that collects failures: the
    # message names the label, never the output, so nothing the scenario printed reaches it.
    secret = 'hunter-secret-42'
    shell = ScenarioShell(reply=lambda launch, input, label: (3, f'progress\nthe password is {secret}\n'.encode()))
    with pytest.raises(Failure) as failure:
        Scenarios(unit_context(tmp_path, shell, [secret])).run('profiles', 'live', {}, args=('create',),
                                                               label='scenario-check', timeout=60, check=check)
    assert str(failure.value) == 'scenario-check: the last line of output is not a JSON object'


@pytest.mark.parametrize('sudo', [True, False])
def test_the_report_step_names_scenario_action_and_wrappers(tmp_path, sudo):
    shell = ScenarioShell(reply=passing)
    Scenarios(unit_context(tmp_path, shell)).run('user_update', 'preflight', {}, args=('first', 'second-word'),
                                                 label='scenario-step', timeout=60, sudo=sudo)
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert call.options == {'shown': ['user_update.py', 'preflight', 'first', 'second-word'],
                                'via': ['delivery check', 'python3']}
        # The transport adds the wrappers unwrap finds in the argv before the runner's own.
        program, wrappers = unwrap(call.argv)
        assert [*wrappers, *call.options['via']] == [*(['sudo'] if sudo else []), 'delivery check', 'python3']
        assert program[:2] == ['sh', '-c']
        guarded = split_guarded(call.argv)
        assert guarded.sudo is sudo and guarded.request_path is None
        assert guarded.directory == REMOTE + '/scenarios'
        assert guarded.launch == ['python3', '-B', REMOTE + '/scenarios/user_update.py', 'preflight', 'first',
                                  'second-word']


@pytest.mark.parametrize('tools_path', [True, False])
@pytest.mark.parametrize('sudo', [True, False])
def test_tools_path_runs_the_system_interpreter_after_the_bundle_path(tmp_path, tools_path, sudo):
    # Under the bundle's PATH, env would find a python3 in tools/bin first; the system one is named by path,
    # after the bundle check. A private mount needs root, so only the sudo runs ask for one; an outer
    # timeout is refused with tools_path, so only the runs without it have one.
    shell = ScenarioShell(reply=passing)
    ctx = unit_context(tmp_path, shell)
    fake_bundle(tmp_path / 'tools')
    ctx.args = SimpleNamespace(tools_dir=str(tmp_path / 'tools'))
    Scenarios(ctx).run('profile_tools_lifecycle', 'run', {}, label='scenario-tools', timeout=1000, sudo=sudo,
                       private_mount=sudo, tools_path=tools_path,
                       **({} if tools_path else {'budget': 900, 'kill_after': 75}))
    assert len(shell.runs()) == 2
    mount = ['unshare', '--mount', '--propagation', 'private'] if sudo else []
    for call in shell.runs():
        guarded = split_guarded(call.argv)
        assert guarded.sudo is sudo
        if tools_path:
            bundle = bundle_guard(ctx, launch=True)
            assert bundle[:3] == ['sh', '-c', LAUNCH_GUARD]
            assert guarded.launch == [*mount, *bundle, 'env', f'PATH={REMOTE}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                                      '/usr/bin/python3', '-B', SCENARIOS_DIR + '/profile_tools_lifecycle.py',
                                      'run']
        else:
            assert guarded.launch == [*mount, 'timeout', '--kill-after=75', '900', 'python3', '-B',
                                      SCENARIOS_DIR + '/profile_tools_lifecycle.py', 'run']
            assert 'env' not in call.argv and not [word for word in call.argv if word.startswith('PATH=')]
        assert call.options['via'] == ['delivery check', *(['unshare --mount'] if sudo else []),
                                       *(['bundle check', 'env PATH'] if tools_path else ['timeout 900s']), 'python3']


def test_args_given_as_a_string_are_refused_before_any_shell_call(tmp_path):
    # 'create' as a string would otherwise start the scenario with the words c, r, e, a, t, e.
    shell = ScenarioShell()
    with pytest.raises(ValueError, match='sequence of words'):
        Scenarios(unit_context(tmp_path, shell)).run('profiles', 'live', {}, args='create', label='scenario-args',
                                                     timeout=60)
    assert shell.calls == []


@pytest.mark.parametrize(('budget', 'kill_after'), [
    (180, None), (None, 30), (0, 30), (180, 0), (-180, 30), (180.0, 30), ('180', 30), (True, 30), (180, '30')])
def test_an_outer_timeout_needs_both_positive_whole_seconds(tmp_path, budget, kill_after):
    shell = ScenarioShell()
    with pytest.raises(ValueError, match='budget and kill_after'):
        Scenarios(unit_context(tmp_path, shell)).run('mediabox_service', 'run', {}, label='scenario-budget',
                                                     timeout=60, budget=budget, kill_after=kill_after)
    assert shell.calls == []


UNIT = 'fone-user-update-' + 'a' * 32 + '-' + 'b' * 32 + '.service'


@pytest.mark.parametrize('options', [{'unit': UNIT, 'runtime': 60}, {'budget': 900, 'kill_after': 75},
                                     {'budget': 900}], ids=['unit', 'outer-timeout', 'budget-only'])
def test_tools_path_is_refused_with_a_unit_or_an_outer_timeout(tmp_path, options):
    # A unit's request file would be written before the bundle check, so its 95 retry would end in
    # 96; a timeout wrapper forks, so python3 would no longer be sudo's direct child.
    shell = ScenarioShell()
    ctx = unit_context(tmp_path, shell)
    fake_bundle(tmp_path / 'tools')
    ctx.args = SimpleNamespace(tools_dir=str(tmp_path / 'tools'))
    with pytest.raises(ValueError, match='^tools_path refuses'):
        Scenarios(ctx).run('launcher', 'launch', {'output': REMOTE + '/results'}, args=('cpu',), label='dut-cpu',
                           timeout=60, tools_path=True, **options)
    assert shell.calls == []


def test_95_without_tools_path_is_the_scenarios_own_exit_code(tmp_path):
    # Only a tools_path launch has the bundle check; elsewhere 95 is what the scenario returned.
    shell = ScenarioShell(reply=lambda launch, input, label: (95, json.dumps(REFUSED).encode() + b'\n'))
    with pytest.raises(Failure, match='^scenario-95: exit 95 contradicts the reply status failed$'):
        Scenarios(unit_context(tmp_path, shell)).run('profiles', 'live', {}, args=('create',), label='scenario-95',
                                                     timeout=60)
    # The delivery of the first call, then one launch: nothing else is recovered.
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'run']


def tools_path_context(tmp_path, shell, ensured):
    """A unit context with a host bundle; ``dut.tools.ensure`` records itself in ``ensured``."""
    ctx = unit_context(tmp_path, shell)
    fake_bundle(tmp_path / 'tools')
    ctx.args = SimpleNamespace(tools_dir=str(tmp_path / 'tools'))
    ctx.dut = SimpleNamespace(tools=SimpleNamespace(ensure=lambda: ensured.append('ensure')))
    return ctx


def test_shown_launch_names_the_scenario_last_in_via(tmp_path):
    # The report shows the tool command; the launcher, its action and its words end via.
    envelope = {'status': 'passed', 'value': {'stage': 'cpu', 'status': 'pass'}, 'error': None, 'diagnostics': {},
                'steps': []}
    shell = FixedShell((0, json.dumps(envelope).encode() + b'\n'))
    ctx = tools_path_context(tmp_path, shell, [])
    assert Scenarios(ctx).run('launcher', 'launch', {'output': REMOTE + '/results'}, args=('cpu',), label='dut-cpu',
                              timeout=60, tools_path=True, shown=['stress-ng', '--cpu', '0']) == envelope
    (call,) = shell.runs()
    assert call.options == {'shown': ['stress-ng', '--cpu', '0'],
                            'via': ['delivery check', 'bundle check', 'env PATH', 'python3', 'launcher.py launch cpu']}


@pytest.mark.parametrize('codes', [(97, 95, 97)], ids=['97-95-97'])
def test_a_repeated_guard_refusal_is_not_launched(tmp_path, codes):
    # A 95 in between does not reset the 97 already recovered: the second 97 is not delivered again.
    shell = FixedShell(*((code, b'') for code in codes))
    ensured = []
    with pytest.raises(NotLaunched, match='^dut-cpu: the scenario files are still not verified on the DUT$'):
        Scenarios(tools_path_context(tmp_path, shell, ensured)).run(
            'launcher', 'launch', {'output': REMOTE + '/results'}, args=('cpu',), label='dut-cpu', timeout=60,
            tools_path=True)
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'upload', 'run', 'run']
    assert [call.options['path'] for call in shell.uploads()] == [
        f'{REMOTE}/scenarios/{path.name}' for path in closure('launcher')]
    assert ensured == ['ensure']
    assert shell.answers == []


SCENARIOS_DIR = REMOTE + '/scenarios'
NETWORK = {'username': 'fone', 'address': '192.0.2.10'}
# What a user-update writer sends: the SSH identity the transport shows anyway, and more.
WRITER_REQUEST = {'token': 'c' * 32, 'username': 'fone', 'ssh_address': '192.0.2.10',
                  'original': {'name': '@Original', 'entries': ['a.conf', {'b.conf': 'digest'}]}}
PASSED = {'status': 'passed', 'value': {'seen': True}, 'error': None, 'diagnostics': {}, 'steps': []}


def unit_mode_context(tmp_path, shell, secrets=()):
    ctx = unit_context(tmp_path, shell, secrets)
    ctx.network = dict(NETWORK)
    return ctx


# The writer launch domains/profiles/user_update.py built at e7aad3f, after `sudo -n`, for a
# unit and RuntimeMaxSec of 1620: the systemd-run options, then the reader command, then the
# request file (then <remote>/user-update-<token>/, now the scenario directory).
TODAY_WRITER = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=' + UNIT,
                '--property=Type=exec', '--property=Slice=system.slice', '--property=KillMode=control-group',
                '--property=SendSIGKILL=yes', '--property=TimeoutStopSec=10s', '--property=RuntimeMaxSec=1620',
                '--property=ExecCondition=/usr/bin/test ! -e /run/' + UNIT + '.cancelled',
                'unshare', '--mount', '--propagation', 'private',
                'python3', '-B', SCENARIOS_DIR + '/user_update.py', 'create', SCENARIOS_DIR + '/' + UNIT + '.json']


def test_writer_unit_carries_the_fence_kill_mode_and_runtime_bound(tmp_path):
    shell = ScenarioShell(reply=lambda launch, input, label: (0, json.dumps(PASSED).encode() + b'\n'))
    assert Scenarios(unit_mode_context(tmp_path, shell)).run(
        'user_update', 'create', WRITER_REQUEST, label='user-update-create', timeout=1650, unit=UNIT, runtime=1620,
        private_mount=True) == PASSED
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert call.argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        guarded = split_guarded(call.argv)
        assert guarded.launch == TODAY_WRITER
        # systemd-run takes its options before the command: all of them precede unshare.
        options = guarded.launch[1:guarded.launch.index('unshare')]
        assert all(option.startswith('--') for option in options) and len(options) == 12
        # The guard writes the request file the scenario is given as its last argument.
        assert guarded.request_path == SCENARIOS_DIR + '/' + UNIT + '.json' == guarded.launch[-1]
        assert call.input == json.dumps(WRITER_REQUEST).encode()
        assert (call.label, call.timeout) == ('user-update-create', 1650)
        assert call.options == {'shown': ['user_update.py', 'create', UNIT + '.json'],
                                'via': ['delivery check', 'systemd-run', 'unshare --mount', 'python3']}
        # Outermost first: sudo (from the argv), then the runner's wrappers.
        assert [*unwrap(call.argv)[1], *call.options['via']] == [
            'sudo', 'delivery check', 'systemd-run', 'unshare --mount', 'python3']


@pytest.mark.parametrize(('secrets', 'request_value', 'secret', 'escaped'), [
    ([], WRITER_REQUEST, True, False),
    (['hunter-secret-42'], {**WRITER_REQUEST, 'original': {'entries': ['a', {'deep': 'x-hunter-secret-42-y'}]}},
     False, False),
    # JSON escapes these: the text holds `quo\"te\\slash` and `pässwörd`, only the
    # decoded value holds the secret.
    (['quo"te\\slash'], {**WRITER_REQUEST, 'note': 'is quo"te\\slash here'}, False, True),
    (['pässwörd'], {**WRITER_REQUEST, 'note': 'pässwörd'}, False, True),
    # A key is a string of the request too.
    (['hunter-secret-42'], {**WRITER_REQUEST, 'hunter-secret-42': 1}, False, False),
    # A short secret refuses when a value or a key equals it.
    (['flip'], {**WRITER_REQUEST, 'note': 'flip'}, False, False),
    (['flip'], {**WRITER_REQUEST, 'flip': 1}, False, False),
    # From eight characters on, inside longer text too.
    (['abcdefgh'], {**WRITER_REQUEST, 'note': 'x-abcdefgh-y'}, False, False),
])
def test_request_file_mode_is_refused_for_a_secret_request(tmp_path, secrets, request_value, secret, escaped):
    for value in secrets:
        assert (value.encode() in json.dumps(request_value).encode()) is not escaped
    shell = ScenarioShell()
    ctx = unit_mode_context(tmp_path, shell, secrets)
    with pytest.raises(ValueError, match='never written to a request file') as refused:
        Scenarios(ctx).run('user_update', 'create', request_value, label='user-update-create', timeout=1650,
                           unit=UNIT, runtime=1620, private_mount=True, secret=secret)
    assert shell.calls == []
    assert not [value for value in secrets if value in str(refused.value)]
    # The same answer without a launch, for a caller that decides before it records the unit.
    with pytest.raises(ValueError, match='never written to a request file'):
        Scenarios(ctx).refuse_request_file(request_value, 'user-update-create', secret=secret)
    assert shell.calls == []


@pytest.mark.parametrize(('secrets', 'request_value'), [
    # The password equals the user name: every step already shows `ssh fone@192.0.2.10`, so the
    # request may carry that user and address.
    (['fone'], WRITER_REQUEST),
    # A secret under eight characters inside a longer string: a home directory, a NetworkManager
    # connection named after a lab, a seven-character value in text.
    (['fone'], {**WRITER_REQUEST, 'home': '/home/fone'}),
    (['flip'], {**WRITER_REQUEST, 'original': {'update_guard': {'flipper-lab.nmconnection': 'digest'}}}),
    (['abcdefg'], {**WRITER_REQUEST, 'note': 'x-abcdefg-y'}),
])
def test_request_file_mode_allows_the_ssh_identity_and_short_secrets_inside_text(tmp_path, secrets, request_value):
    shell = ScenarioShell(reply=lambda launch, input, label: (0, json.dumps(PASSED).encode() + b'\n'))
    ctx = unit_mode_context(tmp_path, shell, secrets=secrets)
    Scenarios(ctx).refuse_request_file(request_value, 'user-update-create')
    assert Scenarios(ctx).run('user_update', 'create', request_value, label='user-update-create', timeout=1650,
                              unit=UNIT, runtime=1620, private_mount=True) == PASSED
    launch = shell.runs()[-1]
    assert split_guarded(launch.argv).request_path == SCENARIOS_DIR + '/' + UNIT + '.json'
    assert launch.input == json.dumps(request_value).encode()


def test_unit_mode_maps_96_to_a_named_failure(tmp_path):
    shell = FixedShell((96, b''))
    with pytest.raises(Failure) as failure:
        Scenarios(unit_mode_context(tmp_path, shell)).run('user_update', 'create', WRITER_REQUEST,
                                                          label='user-update-create', timeout=1650, unit=UNIT,
                                                          runtime=1620, private_mount=True)
    assert str(failure.value) == ('user-update-create: the request file already exists or could not be written '
                                  'on the DUT')
    assert type(failure.value) is NotLaunched
    assert [call.kind for call in shell.calls] == ['run']


@pytest.mark.parametrize(('error', 'raised'), [
    (Failure('scenario-upload: exit 1: upload refused'), NotLaunched),
    (ConnectionLost('lost SSH during the delivery'), ConnectionLost),
    (CommandTimeout('scenario-upload: no result within 60 seconds'), CommandTimeout),
], ids=['refused', 'lost', 'timeout'])
def test_a_failed_delivery_after_97_is_not_launched_unless_the_transport_failed(tmp_path, error, raised):
    shell = FixedShell((97, b''))

    def upload(path, contents, label):
        shell.calls.append(SimpleNamespace(kind='upload', label=label))
        raise error
    shell.upload = upload
    with pytest.raises(Failure, match=re.escape(str(error))) as failure:
        Scenarios(unit_context(tmp_path, shell)).run('profiles', 'live', {}, args=('create',),
                                                     label='scenario-upload', timeout=60)
    assert type(failure.value) is raised
    assert [call.kind for call in shell.calls] == ['run', 'upload']


@pytest.mark.parametrize('options', [
    {'unit': UNIT, 'runtime': 1620, 'budget': 1620, 'kill_after': 30},
    {'unit': UNIT, 'runtime': 1620, 'budget': 1620},
    {'unit': UNIT, 'runtime': 1620, 'kill_after': 30},
    {'unit': UNIT},
    {'unit': UNIT, 'runtime': 0},
    {'unit': UNIT, 'runtime': 1620.0},
    {'unit': UNIT, 'runtime': '1620'},
    {'unit': UNIT, 'runtime': True},
    {'unit': UNIT, 'runtime': 1620, 'request': None},
    {'runtime': 1620},
    {'unit': 'fone-user-update', 'runtime': 1620},
    {'unit': 'Fone-user-update.service', 'runtime': 1620},
    {'unit': '-fone.service', 'runtime': 1620},
    {'unit': '../fone.service', 'runtime': 1620},
    {'unit': 'fone update.service', 'runtime': 1620},
    {'unit': 'fone.service;reboot', 'runtime': 1620},
    {'unit': ['fone.service'], 'runtime': 1620},
])
def test_unit_mode_refuses_an_outer_budget_and_needs_a_runtime_and_a_request(tmp_path, options):
    options = {'request': WRITER_REQUEST, **options}
    request = options.pop('request')
    shell = ScenarioShell()
    with pytest.raises(ValueError):
        Scenarios(unit_mode_context(tmp_path, shell)).run('user_update', 'create', request,
                                                          label='user-update-create', timeout=1650, **options)
    assert shell.calls == []


@pytest.mark.parametrize('options', [{'unit': UNIT, 'runtime': 1620}, {'private_mount': True},
                                     {'unit': UNIT, 'runtime': 1620, 'private_mount': True}])
def test_root_only_options_are_refused_without_sudo(tmp_path, options):
    shell = ScenarioShell()
    with pytest.raises(ValueError, match='run under sudo'):
        Scenarios(unit_mode_context(tmp_path, shell)).run('user_update', 'create', WRITER_REQUEST,
                                                          label='user-update-create', timeout=1650, sudo=False,
                                                          **options)
    assert shell.calls == []


def test_remove_deletes_the_closure_and_the_named_request_files_under_sudo(tmp_path):
    second = UNIT.replace('a' * 32, 'd' * 32)
    ctx = unit_mode_context(tmp_path, None)
    seen = []

    def removal(argv, label, input):
        # The command runs inside the step: its title is the last thing reported so far.
        seen.append(json.loads(reported_text(ctx)[-1]))
        return 0, b''
    ctx.shell = shell = ScenarioShell(handler=removal)
    Scenarios(ctx).remove('user_update', label='user-update-remove-probes', requests=[UNIT, second])
    assert [(call.argv, call.label, call.timeout) for call in shell.calls] == [(
        ['sudo', '-n', 'rm', '-f', '--', SCENARIOS_DIR + '/user_update.py', SCENARIOS_DIR + '/profiles.py',
         SCENARIOS_DIR + '/_profile_volume.py', SCENARIOS_DIR + '/' + UNIT + '.json',
         SCENARIOS_DIR + '/' + second + '.json'],
        'user-update-remove-probes', 15)]
    assert seen == ['Remove the delivered scenario files from the DUT']
    # Without requests only the closure; a malformed unit name or a bare string removes nothing.
    Scenarios(ctx).remove('user_update', label='user-update-remove-probes')
    assert shell.calls[-1].argv[5:] == [SCENARIOS_DIR + '/user_update.py', SCENARIOS_DIR + '/profiles.py',
                                        SCENARIOS_DIR + '/_profile_volume.py']
    for requests in (['../x.service'], ['x.service; rm -rf /'], UNIT):
        with pytest.raises(ValueError):
            Scenarios(ctx).remove('user_update', label='user-update-remove-probes', requests=requests)
    assert len(shell.calls) == 2


def scenario_context(tmp_path, shell):
    """A context whose call sites reach the runner over ``shell``, with all the time they ask for."""
    ctx = unit_context(tmp_path, shell)
    ctx.remaining = lambda cap: cap
    ctx.dut = SimpleNamespace(scenarios=Scenarios(ctx))
    return ctx


def enveloped(launch, input, label):
    return 0, b'{"status": "passed", "value": {"seen": true}, "error": null, "diagnostics": {}, "steps": []}\n'


# action -> the scenario file Applications starts for it
APPLICATION_FILES = {'ipc': 'flipctl_ipc', 'frame': 'flipctl_frame', 'apps-remove': 'apps_remove',
                     'apps-unknown': 'apps_unknown', 'apps-lifecycle': 'apps_lifecycle', 'mediabox': 'mediabox_service'}


@pytest.mark.parametrize('action', sorted(APPLICATIONS))
def test_applications_start_their_scenario_file_under_sudo_and_an_outer_timeout(tmp_path, action):
    shell = ScenarioShell(reply=enveloped)
    assert Applications(scenario_context(tmp_path, shell)).observe(action) == {'seen': True}
    name = APPLICATION_FILES[action]
    # Delivered by the first call: the scenario file, then its panel helper, into the scenario directory.
    assert [call.options['path'] for call in shell.uploads()] == [f'{REMOTE}/scenarios/{name}.py',
                                                                  REMOTE + '/scenarios/_panel.py']
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert call.argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        assert split_guarded(call.argv).launch == ['timeout', '--kill-after=30', '180', 'python3', '-B',
                                                   f'{REMOTE}/scenarios/{name}.py', 'run']
        assert call.timeout == 220 and re.fullmatch('applications-[0-9a-f]{12}', call.label)
        assert call.options == {'shown': [name + '.py', 'run'],
                                'via': ['delivery check', 'timeout 180s', 'python3']}


@pytest.mark.parametrize('action', sorted(APPLICATIONS))
def test_applications_send_only_the_scenario_inputs_on_stdin(tmp_path, action):
    # The file is the scenario: no action word in the request, only the panel port where the file reads it.
    shell = ScenarioShell(reply=enveloped)
    Applications(scenario_context(tmp_path, shell)).observe(action, port=8123)
    for call in shell.runs():
        assert json.loads(call.input) == ({'port': 8123} if action in ('frame', 'apps-remove', 'apps-unknown') else {})


@pytest.mark.parametrize(('action', 'name', 'budget', 'ssh_timeout'),
                         [('profile-lifecycle', 'profile_tools_lifecycle', 900, 1000),
                          ('linux-update', 'linux_update', 1700, 1800)])
def test_profile_tools_launch_under_sudo_a_private_mount_and_an_outer_timeout(tmp_path, monkeypatch, action, name,
                                                                               budget, ssh_timeout):
    monkeypatch.setenv('FO_TEST_LINUX_UPDATE_BUILD', '1300')
    monkeypatch.delenv('FO_TEST_LINUX_UPDATE_SOURCE_BUILD', raising=False)
    shell = ScenarioShell(reply=enveloped)
    assert Profiles(scenario_context(tmp_path, shell)).observe(action) == {'seen': True}
    assert [call.options['path'] for call in shell.uploads()] == [REMOTE + '/scenarios/' + name + '.py',
                                                                  REMOTE + '/scenarios/_profile_volume.py']
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert call.argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        # Today's order: the namespace outermost, then the bound, then the interpreter.
        assert split_guarded(call.argv).launch == ['unshare', '--mount', '--propagation', 'private',
                                                   'timeout', '--kill-after=75', str(budget), 'python3', '-B',
                                                   REMOTE + '/scenarios/' + name + '.py', 'run']
        assert call.timeout == ssh_timeout and re.fullmatch('profiles-[0-9a-f]{12}', call.label)
        assert call.options == {'shown': [name + '.py', 'run'],
                                'via': ['delivery check', 'unshare --mount', f'timeout {budget}s', 'python3']}
        # The file is the scenario: the request carries only its inputs.
        assert json.loads(call.input) == ({} if action == 'profile-lifecycle'
                                          else {'build': '1300', 'source_build': None})


CATALOG = {'root': {'fsroot': '/@Desktop'}, 'entries': [],
           'listing': 'NAME  TYPE  ID  CREATED  LAST_USED  SIZE  PARENT  ORIGIN\n'
                      '@Desktop  <- booted  profile  300  today  now  1G  -  -\n'}


def test_catalog_and_live_probes_launch_under_sudo_and_a_private_mount(tmp_path):
    def assert_guarded(call, *launch_words):
        assert call.argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        assert split_guarded(call.argv).launch == ['unshare', '--mount', '--propagation', 'private', 'python3', '-B',
                                                   REMOTE + '/scenarios/profiles.py', *launch_words]
        assert call.options['via'] == ['delivery check', 'unshare --mount', 'python3']

    # The catalog: no request, so an empty stdin rather than the controller's; its value in the envelope.
    shell = ScenarioShell(reply=lambda launch, input, label: (0, (json.dumps(
        {'status': 'passed', 'value': CATALOG, 'error': None, 'diagnostics': {}, 'steps': []}) + '\n').encode()))
    ctx = scenario_context(tmp_path, shell)
    value = Profiles(ctx).snapshot()
    assert value['profiles'] == [{'name': '@Desktop', 'booted': True, 'id': '300'}]
    # One attachment: the value enriched on the host, as before the envelope.
    recorded = reported_text(ctx)
    title = json.dumps('Product profile catalog and boot entries')
    assert recorded.count(title) == 1 and recorded[recorded.index(title) + 1] == json.dumps(value)
    assert [call.options['path'] for call in shell.uploads()] == [REMOTE + '/scenarios/profiles.py']
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert_guarded(call, 'catalog')
        assert (call.label, call.timeout, call.input) == ('product-profiles', 60, b'')

    # A live probe: its action in argv, its request (with the scenario token) only on stdin.
    shell = ScenarioShell(reply=enveloped)
    ctx = scenario_context(tmp_path, shell)
    ctx.known_hosts = tmp_path / 'known_hosts'
    scenario = ProfileScenario(ctx, 'Desktop')
    assert scenario._probe('preflight') == {'seen': True}
    assert scenario._probe('create') == {'seen': True}
    scenario.request['stock_pack'] = {'name': 'stock'}
    assert scenario._probe('create') == {'seen': True}
    runs = shell.runs()
    assert [(call.label, call.timeout) for call in runs] == [
        ('profile-desktop-preflight', 90), ('profile-desktop-preflight', 90), ('profile-desktop-create', 90),
        ('profile-desktop-create', 210)]
    for call, action in zip(runs, ['preflight', 'preflight', 'create', 'create']):
        assert_guarded(call, 'live', action)
        assert call.options['shown'] == ['profiles.py', 'live', action]
        assert json.loads(call.input)['token'] == scenario.request['token']
        assert scenario.request['token'] not in json.dumps(call.argv)
    # Each probe attaches its envelope once under the action's title.
    recorded = reported_text(ctx)
    assert [recorded.count(json.dumps('Product profile ' + action)) for action in ('preflight', 'create')] == [1, 2]


def test_a_failed_live_probe_raises_exactly_failure_with_its_text_and_attaches_its_envelope(tmp_path):
    failed = {'status': 'failed', 'value': None, 'diagnostics': {}, 'steps': [],
              'error': 'RuntimeError: Creation refused; cleanup: top-level volume was left mounted at /run/x'}
    shell = ScenarioShell(reply=lambda launch, input, label: (1, (json.dumps(failed) + '\n').encode()))
    ctx = scenario_context(tmp_path, shell)
    ctx.known_hosts = tmp_path / 'known_hosts'
    with pytest.raises(Failure) as failure:
        ProfileScenario(ctx, 'Desktop')._probe('create')
    assert type(failure.value) is Failure and failure.value.reply == failed
    assert str(failure.value) == 'Product profile create: ' + failed['error']
    recorded = reported_text(ctx)
    title = json.dumps('Product profile create')
    assert recorded.count(title) == 1 and recorded[recorded.index(title) + 1] == json.dumps(failed)


WIFI_PASSPHRASE = 'wifi-masked-Passphrase-61'


def wifi_reply(launch, input, label):
    """A passed join of every requested AP, shaped like scenarios/wifi.py's envelope."""
    aps = json.loads(input)['aps']
    rows = [{**{key: ap[key] for key in ('ssid', 'security', 'band', 'bssid')}, 'interface': 'wlan0',
             'address': '172.31.250.10', 'channel': 6, 'seconds': 1.0, 'gateway_ping': 'passed',
             'default_route_unchanged': True} for ap in aps]
    value = {'connections': rows, 'scans': [],
             'restoration': {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                             'temporary_profiles_removed': len(rows)}}
    return 0, (json.dumps({'status': 'passed', 'value': value, 'error': None, 'diagnostics': {}, 'steps': []})
               + '\n').encode()


def station_bench(tmp_path):
    """A run context whose DUT is FakeStationDut, for the transfer across an interruption."""
    suite = Suite(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=900))
    suite.reporting = Reporting(Sanitizer(), enabled=False)
    broker = FakeBroker()
    suite.shell = FakeStationDut(broker)
    return suite, broker


def test_wifi_passphrase_is_a_registered_command_log_secret(tmp_path):
    # The real Commands writes the log; the DUT echoes its whole request, passphrase included,
    # before the reply, as a scenario that printed its input would.
    ctx = local_context(tmp_path / 'output', tmp_path / 'remote')
    with MikroTik(FakeBroker()) as router:
        ap = router.create('MaskedNetwork', passphrase=WIFI_PASSPHRASE)
        reply = wifi_reply(None, json.dumps({'aps': [asdict(ap)]}).encode(), None)[1].decode()
        commands = []

        def echo(command):
            commands.append(command)
            return ['sh', '-c', 'cat; echo; printf "%s" "$1"', 'fone-echo', reply]
        ctx.shell._argv = echo
        ctx.dut.wifi.connect(ap)
    assert ctx.secrets == [WIFI_PASSPHRASE]
    [log] = ctx.output.glob('wifi-*.log')
    text = log.read_text()
    # Non-vacuity: the request did come back, with its passphrase masked.
    assert '"passphrase": "' + REDACTED + '"' in text
    assert [path.name for path in ctx.output.rglob('*') if path.is_file()
            and WIFI_PASSPHRASE.encode() in path.read_bytes()] == []
    assert not [text for text in reported_text(ctx) if WIFI_PASSPHRASE in text]
    assert len(commands) == 1 and WIFI_PASSPHRASE not in commands[0]

    # The transfer registers it before its first DUT call too.
    suite, broker = station_bench(tmp_path / 'transfer')
    station, known = suite.shell, []
    for name in ('run', 'upload'):
        def recording(*args, call=getattr(station, name), **kwargs):
            known.append(WIFI_PASSPHRASE in suite.secrets)
            return call(*args, **kwargs)
        setattr(station, name, recording)
    with MikroTik(broker) as router:
        suite.dut.wifi.transfer_across_interruption(router.create('Held', passphrase=WIFI_PASSPHRASE))
    assert known and all(known) and suite.secrets == [WIFI_PASSPHRASE]


def test_an_open_network_registers_no_secret(tmp_path):
    shell = ScenarioShell(reply=wifi_reply)
    ctx = scenario_context(tmp_path, shell)
    with MikroTik(FakeBroker()) as router:
        open_ap = router.create('OpenNetwork', security='open')
        WifiClient(ctx).connect(open_ap)
        assert ctx.secrets == []
        secured = router.create('SecuredNetwork', passphrase=WIFI_PASSPHRASE)
        WifiClient(ctx).switch(open_ap, secured, secured)
    # Once, and never the empty passphrase of the open network.
    assert ctx.secrets == [WIFI_PASSPHRASE]


def test_wifi_calls_launch_under_sudo_and_name_scenario_and_action(tmp_path):
    def assert_launch(argv, options, action, remote):
        assert argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        guarded = split_guarded(argv)
        assert guarded.sudo and guarded.request_path is None and set(guarded.checks) == {'wifi.py'}
        assert guarded.launch == ['python3', '-B', remote + '/scenarios/wifi.py', action]
        # The report step: the scenario and its action, every wrapper in via.
        assert options == {'shown': ['wifi.py', action], 'via': ['delivery check', 'python3']}
        assert [*unwrap(argv)[1], *options['via']] == ['sudo', 'delivery check', 'python3']

    # join, from connect.
    shell = ScenarioShell(reply=wifi_reply)
    with MikroTik(FakeBroker()) as router:
        WifiClient(scenario_context(tmp_path, shell)).connect(router.create('Launch', passphrase=WIFI_PASSPHRASE))
    assert len(shell.runs()) == 2
    for call in shell.runs():
        assert_launch(call.argv, call.options, 'join', REMOTE)
        assert (call.timeout, json.loads(call.input)['aps'][0]['passphrase']) == (240, WIFI_PASSPHRASE)

    # join and the held-session actions, from the transfer across an interruption.
    suite, broker = station_bench(tmp_path / 'transfer')
    station = suite.shell
    with MikroTik(broker) as router:
        suite.dut.wifi.transfer_across_interruption(router.create('Held', passphrase=WIFI_PASSPHRASE))
    guarded = [call for call in station.calls if call['kind'] == 'run' and split_guarded(call['argv'])]
    actions = [split_guarded(call['argv']).launch[3] for call in guarded]
    assert actions == ['join', 'join', 'wait-down', 'wait-up', 'release']
    for call, action in zip(guarded, actions):
        assert_launch(call['argv'], call['options'], action, suite.remote)
        assert (WIFI_PASSPHRASE.encode() in call['stdin']) is (action == 'join')


def test_wifi_file_removed_between_two_joins_is_delivered_again(tmp_path):
    shell = ScenarioShell(reply=wifi_reply)
    wifi = WifiClient(scenario_context(tmp_path, shell))
    path = REMOTE + '/scenarios/wifi.py'
    with MikroTik(FakeBroker()) as router:
        ap = router.create('Healing', passphrase=WIFI_PASSPHRASE)
        wifi.connect(ap)
        assert [call.kind for call in shell.calls] == ['run', 'upload', 'run']
        # A profile handover: the next root's /var/tmp has no scenario file. The same client,
        # with no memory of the first delivery, sees the guard refuse and delivers again.
        del shell.files[path]
        wifi.connect(ap)
        assert [call.kind for call in shell.calls[3:]] == ['run', 'upload', 'run']
        # Present and current: checked and started, nothing delivered.
        wifi.connect(ap)
    assert [call.kind for call in shell.calls[6:]] == ['run']
    assert [call.options['path'] for call in shell.uploads()] == [path, path]
    assert shell.files[path] == scenario_file('wifi').read_bytes()


# Scenarios.start: a background scenario whose stdout goes to a result file on the DUT.
LISTENING = {'event': 'ready', 'port': 40123}
FINAL = {'status': 'passed', 'value': {'nonce': 'a' * 32}, 'error': None, 'diagnostics': {}, 'steps': []}
LISTENER_REQUEST = {'interface': 'flipusb0', 'address': '10.0.0.1', 'nonce': 'a' * 32, 'note': CANARY}


def listening(line):
    return line.get('event') == 'ready'


def delivered_shell(**options):
    """A ScenarioShell whose scenario directory already holds network_link.py."""
    shell = ScenarioShell(**options)
    path = scenario_file('network_link')
    shell.files[f'{SCENARIOS_DIR}/{path.name}'] = path.read_bytes()
    return shell


def writer(shell, *lines, returncode=None):
    """A start hook that writes ``lines`` into the result file and ends with ``returncode``."""
    def start(launch, input, label, path, process):
        shell.files[path] = b''.join((json.dumps(line) + '\n').encode() if isinstance(line, dict) else line
                                     for line in lines)
        process.returncode = returncode
    return start


@pytest.mark.parametrize('sudo', [True, False])
def test_start_sends_the_request_on_stdin_and_names_scenario_and_action(tmp_path, sudo):
    shell = delivered_shell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8, sudo=sudo) as started:
        assert started.ready == LISTENING
    [call] = shell.backgrounds()
    path = SCENARIOS_DIR + '/net-listener.1.out'
    assert call.argv[:5] == ['sh', '-c', OUTPUT_WRAPPER, 'fone-scenario-output', path]
    result_path, guarded = split_output(call.argv)
    assert result_path == path and guarded.sudo is sudo and guarded.request_path is None
    assert call.argv[5:7] == (['sudo', '-n'] if sudo else ['sh', '-c'])
    assert set(guarded.checks) == {'network_link.py'} and guarded.directory == SCENARIOS_DIR
    assert guarded.launch == ['python3', '-B', SCENARIOS_DIR + '/network_link.py', 'server']
    # The request on stdin and only there; argv and the report step name scenario and action.
    assert call.input == json.dumps(LISTENER_REQUEST).encode()
    assert CANARY not in json.dumps([call.argv, call.options])
    assert (call.label, call.timeout) == ('net-listener', 45)
    assert call.options == {'shown': ['network_link.py', 'server'],
                            'via': ['output > net-listener.1.out', *(['sudo'] if sudo else []), 'delivery check',
                                    'python3']}
    # The transport adds nothing of its own before them: the argv starts with the wrapper's sh.
    assert unwrap(call.argv)[1] == []


def test_start_delivers_on_97_and_starts_once_more(tmp_path):
    shell = ScenarioShell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'http-server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        assert started.ready == LISTENING
    # Attempt 1 refused (the wrapper removed its empty file), one read of it, the delivery,
    # then attempt 2 under a new result file.
    assert [call.kind for call in shell.calls] == ['background', 'run', 'upload', 'background', 'run']
    first, second = shell.backgrounds()
    assert split_output(first.argv)[0] == SCENARIOS_DIR + '/net-listener.1.out'
    assert split_output(second.argv)[0] == SCENARIOS_DIR + '/net-listener.2.out'
    assert second.options['via'][0] == 'output > net-listener.2.out'
    assert [call.input for call in (first, second)] == [json.dumps(LISTENER_REQUEST).encode()] * 2
    # A run label for the upload: the second background start rewrites <label>.log.
    [upload] = shell.uploads()
    assert (upload.label, upload.options['path']) == ('net-listener-listener', SCENARIOS_DIR + '/network_link.py')
    assert {call.label for call in shell.runs()} == {'net-listener-listener'}
    assert SCENARIOS_DIR + '/net-listener.1.out' not in shell.files


def test_start_on_a_local_dut_delivers_reads_and_removes_its_result_file(tmp_path):
    # A real sh, the real Commands and the real wrapper and guard. The hop prints a banner and a
    # decoy reply before every command, so a reply read from the background log would be the decoy.
    ctx = local_runner(tmp_path)
    hop = ctx.shell._argv
    ctx.shell._argv = lambda command: hop('echo "Welcome to Flipper One"; echo \'{"status": "decoy"}\' >&2; '
                                          + command)
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    # The nonce is refused: the scenario prints its failed reply and ends, which this start accepts.
    request = {'nonce': 'not-a-nonce', 'note': CANARY}
    with ctx.dut.scenarios.start('network_link', 'observe', request, label='net-local', timeout=45,
                                 ready=lambda reply: reply.get('status') == 'failed', ready_seconds=20) as started:
        assert started.ready['error'] == 'ValueError: Invalid scenario nonce'
        assert sorted(path.name for path in directory.iterdir()) == ['net-local.2.out', 'network_link.py']
        # The failed envelope collected, not raised: the same line, judged against exit 1.
        reply = started.result(20, check=False)
    assert reply == started.ready and reply['status'] == 'failed'
    # The read removed the result file; attempt 1 left no empty file behind.
    assert sorted(path.name for path in directory.iterdir()) == ['network_link.py']
    logs = {path.name: path.read_text() for path in ctx.output.iterdir()}
    assert sorted(logs) == ['net-local-listener.log', 'net-local-result.log', 'net-local.log']
    # The upload lines survive the second start's log; the background log holds the decoy.
    assert 'fone-upload' in logs['net-local-listener.log'] and 'fone-upload' not in logs['net-local.log']
    assert '"status": "decoy"' in logs['net-local.log']
    assert not [name for name, text in logs.items() if CANARY in text]
    assert not [text for text in reported_text(ctx) if CANARY in text]


def test_start_waits_for_the_ready_reply_and_its_result_removes_the_file(tmp_path):
    path = SCENARIOS_DIR + '/net-listener.1.out'
    states = [b'', b'{"status": "listen', b'{"status": "starting"}\n', (json.dumps(LISTENING) + '\n').encode()]

    def progress(read, process):
        # Each read finds the file one state further, as the listener comes up.
        shell.files[read] = states.pop(0) if states else shell.files[read]
    shell = delivered_shell(progress=progress)
    shell.start = lambda launch, input, label, result, process: None
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        assert started.ready == LISTENING
        reads = shell.runs()
        assert [(call.argv, call.label) for call in reads] == [(['cat', path], 'net-listener-listener')] * 4
        # The listener serves its client, prints its result and ends.
        shell.files[path] += (json.dumps(FINAL) + '\n').encode()
        shell.processes[-1].returncode = 0
        assert started.result(8) == FINAL
    [read] = shell.runs()[4:]
    assert read.argv == ['sh', '-c', RESULT_READ, 'fone-scenario-result', path]
    assert read.label == 'net-listener-result' and read.options['shown'] == ['cat', path]
    assert path not in shell.files


def test_start_fails_when_the_scenario_ends_before_ready_or_never_gets_ready(tmp_path):
    def start(shell, **options):
        return Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                              label='net-listener', timeout=45, ready=listening,
                                                              **{'ready_seconds': 8, **options})
    # Ended with its failed reply: the reply's error is named, and the file stays unread.
    shell = delivered_shell()
    shell.start = writer(shell, {'status': 'failed', 'error': 'OSError: cannot bind'}, returncode=1)
    with pytest.raises(Failure) as failure, start(shell):
        pass
    assert str(failure.value) == ('net-listener: the scenario ended before it was ready (exit 1): '
                                  'OSError: cannot bind')
    assert SCENARIOS_DIR + '/net-listener.1.out' in shell.files
    # Ended with nothing in its file.
    shell = delivered_shell()
    shell.start = writer(shell, returncode=255)
    with pytest.raises(Failure, match=r'^net-listener: the scenario ended before it was ready \(exit 255\)$'), \
            start(shell):
        pass
    # Still running, never ready.
    shell = delivered_shell()
    shell.start = writer(shell, b'{"status": "starting"}\n')
    with pytest.raises(Failure, match=r'^net-listener: the scenario was not ready within 0.3 s$'), \
            start(shell, ready_seconds=0.3):
        pass
    assert shell.processes[-1].returncode == -15  # the local ssh ended with the context
    # A result file already there: 96, and nothing is delivered or started again.
    shell = delivered_shell()
    shell.files[SCENARIOS_DIR + '/net-listener.1.out'] = b'planted\n'
    with pytest.raises(Failure) as failure, start(shell):
        pass
    assert str(failure.value) == (f'net-listener: the result file {SCENARIOS_DIR}/net-listener.1.out '
                                  'already exists on the DUT')
    assert type(failure.value) is NotLaunched
    assert [call.kind for call in shell.calls] == ['background', 'run']
    # Refused twice by the guard.
    shell = ScenarioShell()
    shell.upload = lambda path, contents, label: shell.calls.append(SimpleNamespace(kind='upload', label=label))
    with pytest.raises(Failure) as failure, start(shell):
        pass
    assert str(failure.value) == 'net-listener: the scenario files are still not verified on the DUT'
    assert type(failure.value) is NotLaunched
    assert [call.kind for call in shell.calls] == ['background', 'run', 'upload', 'background', 'run']


def test_a_listener_result_that_does_not_end_in_time_fails_naming_the_label(tmp_path):
    shell = delivered_shell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        with pytest.raises(Failure, match='^net-listener: the scenario did not end within 8 s$'):
            started.result(8)
    # Not read, so not removed.
    assert SCENARIOS_DIR + '/net-listener.1.out' in shell.files


# The ready line of network_link.py before the envelope; never a ready line now, never a reply.
OLD_LISTENING = {'status': 'listening', 'port': 40123}


def test_the_ready_event_alone_is_ready_and_the_old_listening_shape_is_not(tmp_path):
    def start(*lines):
        shell = delivered_shell()
        shell.start = writer(shell, *lines)
        return shell, Scenarios(unit_context(tmp_path, shell)).start(
            'network_link', 'server', LISTENER_REQUEST, label='net-listener', timeout=45, ready=links_listening,
            ready_seconds=0.3)
    # The link client's readiness: the event and nothing else on the line.
    shell, started = start(LISTENING)
    with started as listener:
        assert listener.ready == LISTENING
    shell, started = start(OLD_LISTENING)
    with pytest.raises(Failure, match=r'^net-listener: the scenario was not ready within 0.3 s$'), started:
        pass
    assert shell.processes[-1].returncode == -15


@pytest.mark.parametrize('final', [LISTENING, OLD_LISTENING], ids=['ready-event', 'old-listening'])
@pytest.mark.parametrize('check', [True, False], ids=['check', 'collect'])
def test_a_final_line_that_is_a_ready_line_is_no_reply(tmp_path, final, check):
    path = SCENARIOS_DIR + '/net-listener.1.out'
    shell = delivered_shell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        # The listener ends without printing its envelope: the last line is a ready line.
        if final is not LISTENING:
            shell.files[path] += (json.dumps(final) + '\n').encode()
        shell.processes[-1].returncode = 0
        with pytest.raises(Failure) as raised:
            started.result(8, check=check)
    # A protocol error, also for a caller that collects failed envelopes; the read removed the file.
    assert type(raised.value) is Failure
    assert str(raised.value) == 'net-listener-result: the reply is not a scenario envelope'
    assert path not in shell.files


FAILED_FINAL = {'status': 'failed', 'value': None, 'error': 'RuntimeError: Payload mismatch', 'diagnostics': {},
                'steps': []}
# The local ssh's own end: a lost connection, or the transport's timer (SIGTERM by its pid).
LOCAL_ENDS = pytest.mark.parametrize('local', [255, -15], ids=['ssh-lost', 'transport-timer'])


@LOCAL_ENDS
@pytest.mark.parametrize('final', [FINAL, FAILED_FINAL], ids=['passed', 'failed'])
@pytest.mark.parametrize('check', [True, False], ids=['check', 'collect'])
def test_a_complete_result_is_judged_by_its_own_status_when_the_local_ssh_ended_on_its_own(tmp_path, local, final,
                                                                                           check):
    path = SCENARIOS_DIR + '/net-listener.1.out'
    shell = delivered_shell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        # The listener wrote its whole envelope; then the local ssh ended with its own status,
        # which is not the scenario's exit code.
        shell.files[path] += (json.dumps(final) + '\n').encode()
        shell.processes[-1].returncode = local
        if final is FINAL or not check:
            assert started.result(8, check=check) == final
        else:
            with pytest.raises(Failure) as raised:
                started.result(8, check=check)
            assert type(raised.value) is Failure
            assert str(raised.value) == 'net-listener-result: RuntimeError: Payload mismatch'
            assert raised.value.reply == final
    assert path not in shell.files


@LOCAL_ENDS
@pytest.mark.parametrize('final,message', [
    (None, 'the reply is not a scenario envelope'),
    (b'Traceback (most recent call last):\n', 'the last line of output is not a JSON object'),
    ({**FINAL, 'error': 'set on passed'}, 'the reply is not a scenario envelope'),
], ids=['no-reply', 'garbled', 'not-an-envelope'])
def test_a_missing_or_garbled_result_stays_a_protocol_error_when_the_local_ssh_ended_on_its_own(tmp_path, local,
                                                                                                final, message):
    path = SCENARIOS_DIR + '/net-listener.1.out'
    shell = delivered_shell()
    shell.start = writer(shell, LISTENING)
    with Scenarios(unit_context(tmp_path, shell)).start('network_link', 'server', LISTENER_REQUEST,
                                                        label='net-listener', timeout=45, ready=listening,
                                                        ready_seconds=8) as started:
        if final is not None:
            shell.files[path] += final if isinstance(final, bytes) else (json.dumps(final) + '\n').encode()
        shell.processes[-1].returncode = local
        with pytest.raises(Failure) as raised:
            started.result(8, check=False)
    assert type(raised.value) is Failure and str(raised.value) == 'net-listener-result: ' + message


@pytest.mark.parametrize('options', [{'label': 'Net listener'}, {'label': '../x'}, {'label': 'x/../../y'},
                                     {'action': 'server; reboot'}, {'name': 'network_link.py'}])
def test_start_refuses_malformed_words_before_any_shell_call(tmp_path, options):
    options = {'name': 'network_link', 'action': 'server', 'label': 'net-listener', **options}
    shell = ScenarioShell()
    with pytest.raises(ValueError):
        with Scenarios(unit_context(tmp_path, shell)).start(options['name'], options['action'], {},
                                                            label=options['label'], timeout=45, ready=listening,
                                                            ready_seconds=8):
            pass
    assert shell.calls == []


KODI_STATE = {'position': 2.5, 'speed': 1, 'video': {'codec': 'h264'}}
KODI_PASSED = {'status': 'passed', 'value': KODI_STATE, 'error': None, 'diagnostics': {}, 'steps': []}
KODI_FAILED = {'status': 'failed', 'value': None, 'error': 'RuntimeError: The smoke clip did not start',
               'diagnostics': {}, 'steps': []}


@pytest.mark.parametrize('action', ['menu', 'play', 'pause', 'state', 'resume', 'stop'])
def test_kodi_actions_run_as_the_ssh_user_through_the_runner(tmp_path, action):
    shell = ScenarioShell(reply=lambda launch, input, label: (0, (json.dumps(KODI_PASSED) + '\n').encode()))
    ctx = scenario_context(tmp_path, shell)
    assert MediaBoxSmoke(ctx).kodi(action) == KODI_STATE
    # Delivered by the first call into the scenario directory; no source travels in argv.
    assert [call.options['path'] for call in shell.uploads()] == [SCENARIOS_DIR + '/media_playback.py']
    assert len(shell.runs()) == 2
    source = scenario_file('media_playback').read_text()
    for call in shell.runs():
        assert call.argv[:4] == ['sh', '-c', SCENARIO_GUARD, 'fone-scenario-check'] and 'sudo' not in call.argv
        guarded = split_guarded(call.argv)
        assert guarded.sudo is False and set(guarded.checks) == {'media_playback.py'}
        assert guarded.launch == ['python3', '-B', SCENARIOS_DIR + '/media_playback.py', action]
        # No request: an empty stdin, so the local ssh never reads the controller's.
        assert (call.label, call.timeout, call.input) == ('mediabox-kodi-' + action, 35, b'')
        assert call.options == {'shown': ['media_playback.py', action], 'via': ['delivery check', 'python3']}
        assert source not in json.dumps(call.argv)
    recorded = reported_text(ctx)
    # The attachment holds the whole envelope; the call site returns its value.
    assert recorded.count(json.dumps('Kodi ' + action)) == 1
    assert recorded.index(json.dumps('Kodi ' + action)) + 1 == recorded.index(json.dumps(KODI_PASSED))
    assert json.dumps('Control Kodi: ' + action) in recorded


def test_a_failing_kodi_action_raises_its_error_and_attaches_its_envelope(tmp_path):
    shell = ScenarioShell(reply=lambda launch, input, label: (1, (json.dumps(KODI_FAILED) + '\n').encode()))
    ctx = scenario_context(tmp_path, shell)
    with pytest.raises(Failure) as failure:
        MediaBoxSmoke(ctx).kodi('play')
    assert type(failure.value) is Failure
    assert str(failure.value) == 'mediabox-kodi-play: RuntimeError: The smoke clip did not start'
    assert failure.value.reply == KODI_FAILED
    recorded = reported_text(ctx)
    assert recorded.count(json.dumps('Kodi play')) == 1
    assert recorded.index(json.dumps('Kodi play')) + 1 == recorded.index(json.dumps(KODI_FAILED))


def test_a_kodi_action_whose_rpc_fails_exits_1_with_an_uncoded_failed_envelope(monkeypatch, capsys):
    media_playback = load('media_playback')

    def rpc(method, **params):
        raise RuntimeError(method + ': Kodi closed JSON-RPC')
    monkeypatch.setattr(media_playback, 'rpc', rpc)
    monkeypatch.setattr(media_playback.sys, 'argv', ['media_playback.py', 'play'])
    code = media_playback.main()
    # A failure, not a refusal: exit 1, so a caller's errors= mapping still applies.
    assert code == 1
    reply = scenario_reply(capsys.readouterr().out.encode(), code, 'mediabox-kodi-play')
    assert reply['error'] == 'RuntimeError: Player.GetActivePlayers: Kodi closed JSON-RPC'
    assert 'error_code' not in reply


# Stands in for media_playback.py: an envelope with its action and the user it ran as (geteuid
# follows the sudo shim).
WHO_RUNS = ('import json, os, sys\nprint(json.dumps({"status": "passed", "value": {"action": sys.argv[1],'
            ' "euid": os.geteuid()}, "error": None, "diagnostics": {}, "steps": []}))\n')


def test_root_and_ssh_user_runs_share_one_scenario_directory(tmp_path, monkeypatch):
    # A real sh, the real upload and guard: every delivery is the SSH user's, whoever runs the
    # scenario afterwards, and a root-only file left in the directory blocks no SSH-user run.
    root = tmp_path / 'scenario files'
    root.mkdir()
    (root / 'media_playback.py').write_text(WHO_RUNS)
    monkeypatch.setattr(scenarios, 'SCENARIOS_ROOT', root)
    ctx = local_runner(tmp_path / 'local')
    directory = tmp_path / 'local' / 'var tmp' / 'fone run' / 'scenarios'
    smoke = MediaBoxSmoke(ctx)
    user = os.geteuid()

    def delivered(label):
        return 'fone-upload' in (ctx.output / (label + '.log')).read_text()

    # A root run delivers first, as the earlier root-run scenarios of this root did.
    assert ctx.dut.scenarios.run('media_playback', 'menu', label='root-first',
                                 timeout=30)['value'] == {'action': 'menu', 'euid': 0}
    assert delivered('root-first')
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700 and directory.stat().st_uid == user
    played = directory / 'media_playback.py'
    assert stat.S_IMODE(played.stat().st_mode) == 0o600 and played.stat().st_uid == user
    # A request file root wrote (0600, unreadable to the SSH user) stays beside it.
    request_file = directory / (UNIT + '.json')
    request_file.write_text('{}')
    request_file.chmod(0)
    try:
        # The SSH user verifies root's delivery and runs without a new one.
        assert smoke.kodi('state') == {'action': 'state', 'euid': user}
        assert not delivered('mediabox-kodi-state')
        # A stale file is delivered again by the SSH user, over the file root last verified.
        played.write_text(WHO_RUNS + '# stale\n')
        assert smoke.kodi('pause') == {'action': 'pause', 'euid': user}
        assert delivered('mediabox-kodi-pause')
        # And root verifies the SSH user's delivery.
        assert ctx.dut.scenarios.run('media_playback', 'stop', label='root-again',
                                     timeout=30)['value'] == {'action': 'stop', 'euid': 0}
        assert not delivered('root-again')
    finally:
        request_file.chmod(0o600)
    assert sorted(path.name for path in directory.iterdir()) == sorted(['media_playback.py', UNIT + '.json'])
