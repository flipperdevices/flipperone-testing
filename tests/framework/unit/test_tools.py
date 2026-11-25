"""The host side of a tool run: limits before SSH, the bundle guard, the plan on stdin, replay before judging."""
from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shlex
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from fone_testing.execution.qualification import Suite
from fone_testing.infrastructure.transports.commands import Ssh
from fone_testing.platforms.linux.scenarios import SCENARIO_GUARD
from fone_testing.platforms.linux.tools import BUNDLE_CHECK, LAUNCH_GUARD
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import ConnectionLost, Failure, LoadMonitoringFailed, NotLaunched
from tests.framework.fakes import scenario_loader
from tests.framework.fakes.local_dut import RecordingReporting
from tests.framework.fakes.scenario_shell import split_guarded
from tests.framework.fakes.workload_agent import MEMTESTER_OUTPUT
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_result_contract import GOLDEN_TOOL_ARGV


STRESS_NG_CPU = next(['stress-ng', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'stress-ng' and '--cpu' in args)
STRESS_NG_VM = next(['stress-ng', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'stress-ng' and '--vm' in args)
MEMTESTER = next(['memtester', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'memtester')
HOST_VERDICT_STEP = 'Verify the complete memtester pass on the host'
REMOTE = '/var/tmp/fone-run'
LAUNCHER = ['/usr/bin/python3', '-B', REMOTE + '/scenarios/launcher.py', 'launch']
watchdog = scenario_loader.load('_watchdog')


def printed(reply, lease=None):
    """The envelope line the stage scenario prints for its stage ``reply``, by the device's own printer."""
    output = io.StringIO()
    with redirect_stdout(output):
        watchdog.print_reply(reply, lease)
    return output.getvalue().encode()


def value(reply):
    """What the host returns for a passed stage ``reply``: the envelope's value, without the launch steps."""
    return {key: item for key, item in reply.items() if key != 'steps'}


class OutcomeReporting(RecordingReporting):
    """RecordingReporting that also keeps each step's title with the failure it closed with."""

    def __init__(self):
        super().__init__(Sanitizer())
        self.steps = []

    @contextmanager
    def step(self, title):
        row = [title, None]
        self.steps.append(row)
        try:
            with super().step(title):
                yield
        except Exception as exc:
            row[1] = str(exc)
            raise


def tool_context(tmp_path, reply, *, returncode=0, reporting=None, lease=None):
    """A run context whose DUT shell answers every call with the envelope of ``reply`` and runs nothing."""
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    ctx = RunContext(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                     tools_dir=tools))
    ctx.remote = '/var/tmp/fone-run'
    ctx.reporting = reporting
    ctx.shell.run = Mock(return_value=SimpleNamespace(returncode=returncode, stdout=printed(reply, lease)))
    return ctx


def recorded(reporting, value):
    return reporting.recorded.index(json.dumps(value, ensure_ascii=False))


def passed(argv):
    return {'title': shlex.join(argv), 'status': 'passed'}


@pytest.mark.parametrize('seconds', [0, 121, '120'])
def test_cpu_seconds_out_of_bounds_raise_before_any_ssh_call(tmp_path, seconds):
    ctx = tool_context(tmp_path, {'stage': 'cpu', 'status': 'pass'})
    with pytest.raises(ValueError):
        ctx.dut.compute.cpu(seconds=seconds)
    ctx.shell.run.assert_not_called()


def test_cpu_sends_the_tool_plan_on_stdin_and_shows_the_tool_command(tmp_path):
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)]}
    ctx = tool_context(tmp_path, reply)
    assert ctx.dut.compute.cpu() == value(reply)
    ctx.shell.run.assert_called_once()
    (argv, label), kwargs = ctx.shell.run.call_args
    plan = json.loads(kwargs['input'])
    assert plan['commands'] == [{'argv': STRESS_NG_CPU, 'timeout_seconds': 150}]
    assert plan['max_temp_mc'] is None
    assert plan['monitored'] is True
    # The launcher writes the stage into the results directory the host collects.
    assert plan['output'] == REMOTE + '/results'
    assert argv[:4] == ['sudo', '-n', 'sh', '-c']
    guarded = split_guarded(argv)
    assert set(guarded.checks) == {'launcher.py', '_watchdog.py'}
    assert guarded.launch[-5:] == [*LAUNCHER, 'cpu']
    assert kwargs['shown'] == STRESS_NG_CPU
    assert kwargs['via'] == ['delivery check', 'bundle check', 'env PATH', 'python3', 'launcher.py launch cpu']
    assert kwargs['check'] is False
    assert label == 'dut-cpu'
    assert kwargs['timeout'] == 160


TWO_COMMANDS = [{'argv': ['stress-ng', '--cpu', '1', '--timeout', '1s'], 'timeout_seconds': 10},
                {'argv': ['memtester', '16M', '1'], 'timeout_seconds': 20}]


def test_stage_replays_each_command_as_a_step_and_attaches_no_output(tmp_path):
    reporting = RecordingReporting(Sanitizer())
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(command['argv']) for command in TWO_COMMANDS],
             'output': {'cpu.log': 'returned tool output'}}
    ctx = tool_context(tmp_path, reply, reporting=reporting)
    assert ctx.dut.workloads._stage('cpu', commands=TWO_COMMANDS) == value(reply)
    first, second = (recorded(reporting, row['title']) for row in reply['steps'])
    attached = recorded(reporting, 'DUT workload result')
    assert first < second < attached
    # The envelope is attached once, without the returned tool output.
    assert json.loads(reporting.recorded[attached + 1]) == {
        'status': 'passed', 'value': {'stage': 'cpu', 'status': 'pass'}, 'error': None,
        'diagnostics': {'lease': None}, 'steps': reply['steps']}
    assert not any('returned tool output' in text for text in reporting.recorded)


def test_failed_plan_still_replays_each_command_before_the_stage_failure(tmp_path):
    reporting = OutcomeReporting()
    error = 'Command exited 3: memtester; see cpu.log'
    reply = {'stage': 'cpu', 'status': 'error', 'error': error,
             'steps': [passed(TWO_COMMANDS[0]['argv']),
                       {'title': shlex.join(TWO_COMMANDS[1]['argv']), 'status': 'failed', 'error': error}]}
    ctx = tool_context(tmp_path, reply, returncode=1, reporting=reporting)
    with pytest.raises(Failure, match='Workload cpu failed') as caught:
        ctx.dut.workloads._stage('cpu', commands=TWO_COMMANDS)
    assert not isinstance(caught.value, LoadMonitoringFailed)
    assert reporting.steps == [[reply['steps'][0]['title'], None], [reply['steps'][1]['title'], error]]
    assert recorded(reporting, reply['steps'][1]['title']) < recorded(reporting, 'DUT workload result')


@pytest.mark.parametrize('outcome', ['monitoring', 'failure', 'pass'])
def test_a_plan_run_keeps_the_monitoring_and_failure_mapping(tmp_path, outcome):
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)],
             'output': {'cpu.log': 'stress-ng: metrc: ...'}, 'telemetry': {'error': None}}
    returncode = 0
    if outcome == 'monitoring':
        reply.update(status='error', error='Thermal limit reached', telemetry={'error': 'Thermal limit reached'})
        returncode = 1
    elif outcome == 'failure':
        reply.update(status='error', error='Command exited 2: stress-ng; see cpu.log')
        returncode = 1
    ctx = tool_context(tmp_path, reply, returncode=returncode)
    if outcome == 'pass':
        assert ctx.dut.compute.cpu() == value(reply)
        return
    with pytest.raises(Failure) as caught:
        ctx.dut.compute.cpu()
    assert isinstance(caught.value, LoadMonitoringFailed) == (outcome == 'monitoring')
    assert reply['error'] in str(caught.value)


@pytest.mark.parametrize('returncode', [1, 2])
def test_passing_reply_with_a_failing_exit_code_fails(tmp_path, returncode):
    # The exit code and the envelope disagree: a protocol error of the parser, exactly Failure.
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)]}
    ctx = tool_context(tmp_path, reply, returncode=returncode)
    with pytest.raises(Failure, match=f'^dut-cpu: exit {returncode} contradicts the reply status passed$') as caught:
        ctx.dut.compute.cpu()
    assert type(caught.value) is Failure


@pytest.mark.parametrize('lease', [{'state': 'armed', 'stdout': 'fifo'}, None], ids=['armed', 'no-lease'])
def test_lease_state_becomes_a_parameter_of_the_command_step(tmp_path, lease):
    reporting = RecordingReporting(Sanitizer())
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)]}
    ctx = tool_context(tmp_path, reply, reporting=reporting, lease=lease)
    # The real SSH transport records the Command step; only the ssh process is replaced.
    del ctx.shell.run
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    completed = SimpleNamespace(returncode=0, stdout=b'Welcome to Flipper One\n' + printed(reply, lease))
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=completed):
        assert ctx.dut.compute.cpu() == value(reply)
    step = recorded(reporting, 'Command dut-cpu')
    attached = recorded(reporting, 'DUT workload result')
    facts = [json.loads(text) for text in reporting.recorded[step + 2:attached] if text.startswith('{"')]
    assert facts[0] == {'exit_code': 0}
    if lease is None:
        assert not any('lease' in fact for fact in facts)
    else:
        assert {'lease': 'armed (fifo)'} in facts
        assert json.loads(reporting.recorded[attached + 1])['diagnostics']['lease'] == lease


def memory_reply(**changes):
    return {'stage': 'memory', 'status': 'pass', 'budget_seconds': 60, 'host_verdict': 'memtester',
            'steps': [passed(STRESS_NG_VM), passed(MEMTESTER)], 'output': {'memory.log': MEMTESTER_OUTPUT},
            **changes}


@pytest.mark.parametrize('kwargs', [{'memory': '8G'}, {'iterations': 2}, {'seconds': 61}, {'seconds': 0}],
                         ids=['memory-8G', 'iterations-2', 'seconds-61', 'seconds-0'])
def test_memory_limits_raise_before_any_ssh_call(tmp_path, kwargs):
    ctx = tool_context(tmp_path, memory_reply())
    with pytest.raises(ValueError):
        ctx.dut.compute.memory(**kwargs)
    ctx.shell.run.assert_not_called()


def test_memory_runs_one_stage_with_two_commands_and_a_shared_budget(tmp_path):
    reporting = OutcomeReporting()
    ctx = tool_context(tmp_path, memory_reply(), reporting=reporting)
    ctx.dut.compute.memory()
    ctx.shell.run.assert_called_once()
    (argv, label), kwargs = ctx.shell.run.call_args
    plan = json.loads(kwargs['input'])
    assert split_guarded(argv).launch[-5:] == [*LAUNCHER, 'memory']
    assert label == 'dut-memory'
    assert kwargs['timeout'] == 90
    assert plan['budget_seconds'] == 60
    assert plan['host_verdict'] == 'memtester'
    assert plan['monitored'] is True
    assert plan['commands'] == [
        {'argv': STRESS_NG_VM, 'log': 'memory-stress.log', 'result': 'memory-stress.json', 'timeout_seconds': 50},
        {'argv': ['memtester', '16M', '1'], 'timeout_seconds': None, 'unset_env': ['MEMTESTER_TEST_MASK'],
         'return_output': True},
    ]
    assert kwargs['shown'] == shlex.join(STRESS_NG_VM) + '\n' + shlex.join(MEMTESTER)
    assert kwargs['via'] == ['delivery check', 'bundle check', 'env PATH', 'python3', 'launcher.py launch memory']
    # Both tool lines are replayed in order with their outcome, then the host verdict passes.
    titles = [title for title, _ in reporting.steps]
    assert titles == ['Run RAM stress and a complete memory integrity pass', shlex.join(STRESS_NG_VM),
                      shlex.join(MEMTESTER), HOST_VERDICT_STEP]
    assert all(error is None for _, error in reporting.steps)


def test_memory_fails_on_the_host_when_the_memtester_output_is_incomplete(tmp_path):
    reporting = OutcomeReporting()
    # The DUT passed the stage: memtester exits 0 on a short run, only the host parser sees it.
    reply = memory_reply(output={'memory.log': MEMTESTER_OUTPUT.replace('Done.', '')})
    ctx = tool_context(tmp_path, reply, reporting=reporting)
    with pytest.raises(Failure, match='full pass'):
        ctx.dut.compute.memory()
    assert reporting.steps[-1] == [HOST_VERDICT_STEP, 'memtester did not complete its full pass']


def test_memory_fails_when_the_returned_output_was_truncated(tmp_path):
    ctx = tool_context(tmp_path, memory_reply(truncated=True))
    with pytest.raises(Failure, match='truncated'):
        ctx.dut.compute.memory()


def test_memory_returns_the_host_integrity_result(tmp_path):
    ctx = tool_context(tmp_path, memory_reply())
    result = ctx.dut.compute.memory()
    assert result['integrity']['allocated_bytes'] == 16 * 1024 * 1024
    assert result['integrity']['iterations'] == 1
    assert len(result['integrity']['checks']) == 18
    assert result['host_verdict'] == 'memtester'


CPU_PASS = (0, printed({'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)]}))


class BundleShell:
    """A DUT shell for the bundle tests: answers bundle checks and launches in order, records every call.

    ``checks`` are exit codes of ``Tools.ensure``'s check (``sh -c`` without sudo);
    ``launches`` are ``(exit code, stdout)`` of guarded launches the scenario guard let
    through, or an exception to raise. The guard answers 97 (recorded as ``delivery``)
    until the files it checks were uploaded with the digests it names.
    """

    def __init__(self, checks=(), launches=()):
        self.checks, self.launches = list(checks), list(launches)
        self.calls, self.argvs, self.archives, self.scripts, self.downloads = [], [], [], [], []
        self.files = {}

    def upload(self, path, contents, label):
        self.calls.append(('upload', PurePosixPath(path).name, label))
        self.files[str(path)] = bytes(contents)

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        self.argvs.append(list(argv))
        if argv[:2] == ['sh', '-c']:
            self.calls.append(('check', label))
            return SimpleNamespace(returncode=self.checks.pop(0), stdout=b'')
        guarded = split_guarded(argv)
        if guarded is not None and not all(
                hashlib.sha256(self.files.get(guarded.directory + '/' + name, b'')).hexdigest() == digest
                for name, digest in guarded.checks.items()):
            self.calls.append(('delivery', label))
            return SimpleNamespace(returncode=97, stdout=b'')
        if argv[:4] == ['sudo', '-n', 'sh', '-c']:
            self.calls.append(('launch', label))
            answer = self.launches.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return SimpleNamespace(returncode=answer[0], stdout=answer[1])
        self.calls.append(('run', label))
        return SimpleNamespace(returncode=0, stdout=b'')

    def extract(self, archive, destination, label, timeout=240):
        self.calls.append(('extract', label))
        with tarfile.open(archive) as tar:
            self.archives.append({member.name: tar.extractfile(member).read()
                                  for member in tar.getmembers() if member.isfile()})

    def script(self, source, label, timeout=60, input=None, check=True):
        self.calls.append(('script', label))
        self.scripts.append(source)

    def download(self, argv, destination, label, timeout=100):
        self.calls.append(('download', label))
        self.downloads.append(list(argv))
        Path(destination).write_bytes(b'collected results')


def bundle_context(tmp_path, monkeypatch, shell, factory=RunContext):
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    ctx = factory(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                  tools_dir=str(tools)))
    ctx.remote = '/var/tmp/fone-run'
    ctx.shell = shell
    return ctx


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


PREFLIGHT = ('check', 'dut-tools-preflight')


def delivery(label):
    """The first launch in a root: the scenario guard refuses, the launcher closure is uploaded under ``label``."""
    return [('delivery', label), ('upload', 'launcher.py', label), ('upload', '_watchdog.py', label)]


def test_ensure_checks_by_hash_on_the_dut_on_every_call(tmp_path, monkeypatch):
    shell = BundleShell(checks=[0, 0])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    ctx.dut.tools.ensure()
    ctx.dut.tools.ensure()
    # No memory of the first call: the second asks the DUT again, and nothing is delivered.
    assert shell.calls == [PREFLIGHT, PREFLIGHT]
    # Two values: the remote and the digest of the host's tools/SHA256SUMS.
    assert shell.argvs[0] == ['sh', '-c', BUNDLE_CHECK, 'fone-bundle-check', '/var/tmp/fone-run',
                              sha256(tmp_path / 'tools/SHA256SUMS')]
    assert ctx.remote_created is True


def test_ensure_delivers_on_mismatch_and_checks_versions_including_memtester(tmp_path, monkeypatch):
    shell = BundleShell(checks=[95, 0])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    ctx.dut.tools.ensure()
    assert shell.calls == [PREFLIGHT, ('extract', 'upload-tools'), ('run', 'sudo-preflight'),
                           ('script', 'dut-tools-preflight'), PREFLIGHT]
    delivered, = shell.archives
    # The tar carries the tool bundle and nothing else.
    assert delivered and all(name.startswith('tools/') for name in delivered), sorted(delivered)
    assert delivered['tools/SHA256SUMS'] == (tmp_path / 'tools/SHA256SUMS').read_bytes()
    assert 'tools/bin/stress-ng' in delivered
    version_check, = shell.scripts
    assert "bin/memtester --version 2>&1 | grep '^memtester version '" in version_check
    assert 'sha256sum -c --quiet SHA256SUMS' in version_check
    assert ctx.remote_created is True
    assert not list(tmp_path.glob('nightly-tools-*'))


def test_ensure_fails_when_the_bundle_does_not_verify_after_delivery(tmp_path, monkeypatch):
    shell = BundleShell(checks=[95, 95])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    with pytest.raises(Failure, match='does not match the host bundle after delivery'):
        ctx.dut.tools.ensure()
    assert shell.calls[-1] == PREFLIGHT and len(shell.archives) == 1


@pytest.mark.parametrize('second', ['pass', 'still-stale'])
def test_tool_stage_delivers_and_repeats_once_when_the_bundle_check_fails(tmp_path, monkeypatch, second):
    shell = BundleShell(launches=[(95, b''), CPU_PASS if second == 'pass' else (95, b'')])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    with patch.object(ctx.dut.tools, 'ensure', side_effect=lambda: shell.calls.append(('ensure', None))) as ensure:
        if second == 'pass':
            assert ctx.dut.compute.cpu()['status'] == 'pass'
        else:
            with pytest.raises(Failure, match='dut-cpu: the workload bundle is still not verified on the DUT'):
                ctx.dut.compute.cpu()
    ensure.assert_called_once_with()
    # The same launch under the same label: no new command label, no new log file.
    assert shell.calls == [*delivery('dut-cpu'), ('launch', 'dut-cpu'), ('ensure', None), ('launch', 'dut-cpu')]
    assert shell.argvs[0] == shell.argvs[1] == shell.argvs[2]


def test_tool_stages_start_the_launcher_without_an_outer_timeout(tmp_path):
    # An outer timeout would kill the launcher, which owns its commands' groups and their cleanup:
    # the plan's budget bounds the stage on the DUT, never a timeout wrapper around it.
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(command['argv']) for command in TWO_COMMANDS]}
    ctx = tool_context(tmp_path, reply)
    with patch.object(ctx.dut.scenarios, 'run', wraps=ctx.dut.scenarios.run) as run:
        assert ctx.dut.workloads._stage('cpu', commands=TWO_COMMANDS, budget=60, timeout=90) == value(reply)
    run.assert_called_once()
    (name, action, request), kwargs = run.call_args
    assert (name, action, kwargs['args'], kwargs['label']) == ('launcher', 'launch', ('cpu',), 'dut-cpu')
    assert kwargs['tools_path'] is True
    assert not {'budget', 'kill_after', 'unit', 'runtime'} & set(kwargs)
    assert request['output'] == REMOTE + '/results' and request['budget_seconds'] == 60
    (argv, _), _ = ctx.shell.run.call_args
    assert 'timeout' not in argv and not [word for word in argv if word.startswith('--kill-after')]


class GuardShell:
    """Answers each guarded launch with the next exit code of ``codes`` (0: a passing cpu reply); records every call."""

    def __init__(self, codes):
        self.codes, self.calls = list(codes), []

    def upload(self, path, contents, label):
        self.calls.append(('upload', PurePosixPath(path).name, label))

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        assert split_guarded(argv) is not None, argv
        code = self.codes.pop(0)
        self.calls.append((code, label))
        return SimpleNamespace(returncode=code, stdout=CPU_PASS[1] if code == 0 else b'')


@pytest.mark.parametrize('codes', [(97, 95, 0), (97, 97), (95, 95)], ids=['97-95-0', '97-97', '95-95'])
def test_tool_stage_recovers_each_guard_code_once_under_one_label(tmp_path, monkeypatch, codes):
    # 97: the delivery check found no launcher closure; 95: the bundle check found no bundle.
    # Each is recovered once per launch, under the stage's own label; a repeat is not launched.
    shell = GuardShell(codes)
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    with patch.object(ctx.dut.tools, 'ensure', side_effect=lambda: shell.calls.append(('ensure',))):
        if codes[-1] == 0:
            assert ctx.dut.compute.cpu()['status'] == 'pass'
        else:
            missing = 'scenario files are' if codes[-1] == 97 else 'workload bundle is'
            with pytest.raises(NotLaunched, match=f'^dut-cpu: the {missing} still not verified on the DUT$'):
                ctx.dut.compute.cpu()
    uploads = [('upload', 'launcher.py', 'dut-cpu'), ('upload', '_watchdog.py', 'dut-cpu')]
    assert shell.calls == {(97, 95, 0): [(97, 'dut-cpu'), *uploads, (95, 'dut-cpu'), ('ensure',), (0, 'dut-cpu')],
                           (97, 97): [(97, 'dut-cpu'), *uploads, (97, 'dut-cpu')],
                           (95, 95): [(95, 'dut-cpu'), ('ensure',), (95, 'dut-cpu')]}[codes]
    assert shell.codes == []
    assert ctx.remote_created is (codes[-1] == 0)


def test_tool_stage_guard_precedes_the_tools_path(tmp_path, monkeypatch):
    shell = BundleShell(launches=[CPU_PASS])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    with patch.object(shell, 'run', wraps=shell.run) as run:
        ctx.dut.compute.cpu()
    first, argv = shell.argvs
    # The delivery check comes first and execs the bundle check, which execs env and python3.
    assert first == argv and argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
    launch = split_guarded(argv).launch
    env = launch.index('env')
    assert launch[:3] == ['sh', '-c', LAUNCH_GUARD]
    # sha256sum runs with sudo's PATH: the bundle's bin/ comes only after the check.
    assert 'sha256sum' in launch[2] and 'PATH' not in launch[2] and 2 < env
    assert not any(part.startswith('PATH=') for part in argv[:argv.index('env')])
    assert launch[env + 1] == 'PATH=/var/tmp/fone-run/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin'
    # The system interpreter by path: env must not find a python3 in the bundle's bin/.
    assert launch[env + 2:] == [*LAUNCHER, 'cpu']
    assert launch[3:env] == ['fone-bundle-check', '/var/tmp/fone-run', sha256(tmp_path / 'tools/SHA256SUMS')]
    kwargs = run.call_args.kwargs
    assert kwargs['via'] == ['delivery check', 'bundle check', 'env PATH', 'python3', 'launcher.py launch cpu']
    # The report step: the tool command, and the guards named only in via.
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    assert Ssh(ctx)._shown(argv, shown=kwargs['shown'], via=kwargs['via']) == {
        'shown': STRESS_NG_CPU,
        'via': ['ssh user@192.0.2.10', 'sudo', 'delivery check', 'bundle check', 'env PATH', 'python3',
                'launcher.py launch cpu']}


def test_collect_downloads_the_dut_archive_after_a_lazy_ensure(tmp_path, monkeypatch):
    shell = BundleShell(checks=[95, 0], launches=[(95, b''), CPU_PASS])
    suite = bundle_context(tmp_path, monkeypatch, shell, factory=Suite)
    suite.network = {'address': '192.0.2.10', 'username': 'user'}
    monkeypatch.delenv('FO_LOG_DIR', raising=False)
    monkeypatch.delenv('FO_LEASE', raising=False)
    with patch.object(suite.dut.workloads, 'install') as install:
        suite.dut.compute.cpu()
        suite.collect()
    install.assert_not_called()
    assert shell.calls == [*delivery('dut-cpu'), ('launch', 'dut-cpu'), PREFLIGHT, ('extract', 'upload-tools'),
                           ('run', 'sudo-preflight'), ('script', 'dut-tools-preflight'), PREFLIGHT,
                           ('launch', 'dut-cpu'), ('download', 'collect')]
    download, = shell.downloads
    # Only results/ leaves the DUT: the tool bundle, the scenario files and the retained reference stay.
    assert download == ['sudo', '-n', 'tar', '-czf', '-', '-C', '/var/tmp/fone-run', '--exclude=tools',
                        '--exclude=scenarios', '--exclude=./results/.storage-reference.bin', '.']
    assert suite.remote_created is True
    assert (suite.output / 'dut-evidence.tar.gz').read_bytes() == b'collected results'


@pytest.mark.parametrize('case', ['sudo-password', 'ensure-fails', 'connection-lost', 'launched'])
def test_remote_created_only_after_the_guard_ran(tmp_path, monkeypatch, case):
    launches = {'sudo-password': [(1, b'sudo: a password is required\n')], 'ensure-fails': [(95, b'')],
                'connection-lost': [ConnectionLost('DUT SSH connection failed (exit 255)')], 'launched': [CPU_PASS]}
    # The bundle check itself fails (not 0, not 95): ensure stops before any delivery.
    shell = BundleShell(checks=[1], launches=launches[case])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    if case == 'launched':
        ctx.dut.compute.cpu()
        assert ctx.remote_created is True
        return
    with pytest.raises(Failure):
        ctx.dut.compute.cpu()
    assert ctx.remote_created is False


@pytest.mark.parametrize('missing', ['tools-dir', 'checksum-list'])
def test_tool_run_without_a_workload_bundle_fails_before_ssh(tmp_path, monkeypatch, missing):
    shell = BundleShell(launches=[CPU_PASS])
    ctx = bundle_context(tmp_path, monkeypatch, shell)
    if missing == 'tools-dir':
        del ctx.args.tools_dir
    else:
        (tmp_path / 'tools/SHA256SUMS').unlink()
    for operation in (ctx.dut.compute.cpu, ctx.dut.tools.ensure):
        with pytest.raises(Failure, match=r'This run has no workload bundle \(--nightly-tools-dir\)'):
            operation()
    assert shell.calls == []
