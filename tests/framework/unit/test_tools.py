"""The host side of a tool run: limits before SSH, the plan on stdin, replay before judging."""
from contextlib import contextmanager
import json
import shlex
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed
from tests.framework.fakes.local_dut import RecordingReporting
from tests.framework.fakes.workload_agent import MEMTESTER_OUTPUT
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_result_contract import GOLDEN_TOOL_ARGV


STRESS_NG_CPU = next(['stress-ng', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'stress-ng' and '--cpu' in args)
STRESS_NG_VM = next(['stress-ng', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'stress-ng' and '--vm' in args)
MEMTESTER = next(['memtester', *args] for tool, args in GOLDEN_TOOL_ARGV if tool == 'memtester')
HOST_VERDICT_STEP = 'Verify the complete memtester pass on the host'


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


def tool_context(tmp_path, reply, *, returncode=0, reporting=None):
    """A run context whose DUT shell answers every call with ``reply`` and runs nothing."""
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    ctx = RunContext(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                     tools_dir=tools))
    ctx.remote = '/var/tmp/fone-run'
    ctx.reporting = reporting
    ctx.shell.run = Mock(return_value=SimpleNamespace(returncode=returncode,
                                                      stdout=(json.dumps(reply) + '\n').encode()))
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
    assert ctx.dut.compute.cpu() == reply
    ctx.shell.run.assert_called_once()
    (argv, label, timeout), kwargs = ctx.shell.run.call_args
    plan = json.loads(kwargs['input'])
    assert plan['commands'] == [{'argv': STRESS_NG_CPU, 'timeout_seconds': 150}]
    assert plan['max_temp_mc'] is None
    assert plan['monitored'] is True
    assert argv[:4] == ['sudo', '-n', 'sh', '-c']
    assert argv[-2:] == ['launch', 'cpu']
    assert argv[argv.index('--output') - 1:argv.index('--output') + 2] == [
        '/var/tmp/fone-run/dut_runner.py', '--output', '/var/tmp/fone-run/results']
    assert kwargs['shown'] == STRESS_NG_CPU
    assert kwargs['via'] == ['bundle check', 'env PATH', 'python3', 'dut_runner.py launch cpu']
    assert kwargs['check'] is False
    assert label == 'dut-cpu'
    assert timeout == 160


TWO_COMMANDS = [{'argv': ['stress-ng', '--cpu', '1', '--timeout', '1s'], 'timeout_seconds': 10},
                {'argv': ['memtester', '16M', '1'], 'timeout_seconds': 20}]


def test_stage_replays_each_command_as_a_step_and_attaches_no_output(tmp_path):
    reporting = RecordingReporting(Sanitizer())
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(command['argv']) for command in TWO_COMMANDS],
             'output': {'cpu.log': 'returned tool output'}}
    ctx = tool_context(tmp_path, reply, reporting=reporting)
    assert ctx.dut.workloads._stage('cpu', commands=TWO_COMMANDS) == reply
    first, second = (recorded(reporting, row['title']) for row in reply['steps'])
    attached = recorded(reporting, 'DUT workload result')
    assert first < second < attached
    assert json.loads(reporting.recorded[attached + 1]) == {'stage': 'cpu', 'status': 'pass',
                                                            'steps': reply['steps']}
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
        assert ctx.dut.compute.cpu() == reply
        return
    with pytest.raises(Failure) as caught:
        ctx.dut.compute.cpu()
    assert isinstance(caught.value, LoadMonitoringFailed) == (outcome == 'monitoring')
    assert reply['error'] in str(caught.value)


@pytest.mark.parametrize('lease', [{'state': 'armed', 'stdout': 'fifo'}, None], ids=['armed', 'no-lease'])
def test_lease_state_becomes_a_parameter_of_the_command_step(tmp_path, lease):
    reporting = RecordingReporting(Sanitizer())
    reply = {'stage': 'cpu', 'status': 'pass', 'steps': [passed(STRESS_NG_CPU)]}
    if lease is not None:
        reply['lease'] = lease
    ctx = tool_context(tmp_path, reply, reporting=reporting)
    # The real SSH transport records the Command step; only the ssh process is replaced.
    del ctx.shell.run
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    completed = SimpleNamespace(returncode=0, stdout=b'Welcome to Flipper One\n' + json.dumps(reply).encode() + b'\n')
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=completed):
        assert ctx.dut.compute.cpu() == reply
    step = recorded(reporting, 'Command dut-cpu')
    attached = recorded(reporting, 'DUT workload result')
    facts = [json.loads(text) for text in reporting.recorded[step + 2:attached] if text.startswith('{"')]
    assert facts[0] == {'exit_code': 0}
    if lease is None:
        assert not any('lease' in fact for fact in facts)
    else:
        assert {'lease': 'armed (fifo)'} in facts
        assert json.loads(reporting.recorded[attached + 1])['lease'] == lease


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
    (argv, label, timeout), kwargs = ctx.shell.run.call_args
    plan = json.loads(kwargs['input'])
    assert argv[-2:] == ['launch', 'memory']
    assert label == 'dut-memory'
    assert timeout == 90
    assert plan['budget_seconds'] == 60
    assert plan['host_verdict'] == 'memtester'
    assert plan['monitored'] is True
    assert plan['commands'] == [
        {'argv': STRESS_NG_VM, 'log': 'memory-stress.log', 'result': 'memory-stress.json', 'timeout_seconds': 50},
        {'argv': ['memtester', '16M', '1'], 'timeout_seconds': None, 'unset_env': ['MEMTESTER_TEST_MASK'],
         'return_output': True},
    ]
    assert kwargs['shown'] == shlex.join(STRESS_NG_VM) + '\n' + shlex.join(MEMTESTER)
    assert kwargs['via'] == ['bundle check', 'env PATH', 'python3', 'dut_runner.py launch memory']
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
