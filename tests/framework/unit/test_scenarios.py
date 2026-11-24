"""The scenario runner without a device: delivery, refusal, request handling and its report step.

ScenarioShell answers the guard from the files the runner uploaded to it, as the DUT's
guard answers from its scenario directory. The request and label rules also run through
a local DUT (LocalShell, a real ``sh``), where the real ``Commands`` writes the log files
and report steps.
"""
import json
import shutil
from types import SimpleNamespace

import pytest

from fone_testing.infrastructure.transports.commands import unwrap
from fone_testing.platforms.linux import scenarios
from fone_testing.platforms.linux.scenarios import Scenarios, closure, scenario_file
from fone_testing.reporting.evidence.redaction import REDACTED
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.device_root import FakeRoot, write_interpreter
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import RecordingReporting, local_context, reported_text
from tests.framework.fakes.scenario_shell import ScenarioShell, split_guarded

REMOTE = '/var/tmp/fone-unit'
# A value that must reach the scenario's stdin and nothing else. Not a profile token, so
# the scenario refuses it before it touches the system.
CANARY = 'canary-request-5d1f0b'
REFUSED = {'status': 'failed', 'error': 'ValueError: Invalid profile scenario identity'}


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
        assert ctx.dut.scenarios.run('profiles', 'live', request, args=('create',), label='scenario-canary',
                                     timeout=60) == (1, REFUSED)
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
    shell = ScenarioShell()
    Scenarios(unit_context(tmp_path, shell)).run('user_update', 'preflight', {}, label='scenario-label', timeout=60)
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'upload', 'upload', 'run']
    assert {call.label for call in shell.calls} == {'scenario-label'}

    # On a local DUT: every step is the call's, and its log is the only file.
    ctx = local_runner(tmp_path / 'local')
    ctx.dut.scenarios.run('user_update', 'preflight', {'kind': 'Desktop'}, label='scenario-label', timeout=60)
    titles = [json.loads(text) for text in reported_text(ctx)]
    titles = [title for title in titles if isinstance(title, str)]
    assert titles == ['Command scenario-label'] * 5
    assert sorted(path.name for path in ctx.output.rglob('*')) == ['scenario-label.log']


def test_check_true_raises_with_the_label_exit_and_a_scrubbed_tail(tmp_path):
    secret = 'hunter-secret-42'
    shell = ScenarioShell(reply=lambda launch, input, label: (3, f'progress\nthe password is {secret}\n'.encode()))
    with pytest.raises(Failure) as failure:
        Scenarios(unit_context(tmp_path, shell, [secret])).run('profiles', 'live', {}, args=('create',),
                                                               label='scenario-check', timeout=60, check=True)
    assert str(failure.value) == f'scenario-check: exit 3: progress\nthe password is {REDACTED}\n'
    # Without check the same answer is returned, and its last line is not a reply.
    with pytest.raises(Failure, match='^scenario-check: the last line of output is not a JSON object$'):
        Scenarios(unit_context(tmp_path, shell, [secret])).run('profiles', 'live', {}, args=('create',),
                                                               label='scenario-check', timeout=60)


@pytest.mark.parametrize('sudo', [True, False])
def test_the_report_step_names_scenario_action_and_wrappers(tmp_path, sudo):
    shell = ScenarioShell()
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
