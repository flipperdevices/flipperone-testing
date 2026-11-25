"""The launch stage's plan rules and load-stage services, without a device.

``launcher.main`` (scenarios/launcher.py, loaded the DUT way with its sibling
``_watchdog``) runs in-process with the plan and its output on a patched stdin,
``_watchdog.PROC``/``SYS`` pointing at a fake root (one boot id, one 45000 mC thermal
zone) and commands that are short ``python -c`` programs.
"""
import contextlib
import datetime as dt
import csv
import io
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from fone_testing.platforms.linux.scenarios import ENVELOPE_KEYS, scenario_reply
from fone_testing.platforms.linux.workloads import command_plan
from fone_testing.reporting.evidence.redaction import SENSITIVE_KEY
from tests.framework.fakes import scenario_loader

launcher = scenario_loader.load('launcher')
watchdog = scenario_loader.load('_watchdog')

BOOT = 'boot-1'


@pytest.fixture
def dut(tmp_path):
    root = tmp_path / 'dut'
    (root / 'proc/sys/kernel/random').mkdir(parents=True)
    (root / 'proc/sys/kernel/random/boot_id').write_text(BOOT + '\n')
    zone = root / 'sys/class/thermal/thermal_zone0'
    zone.mkdir(parents=True)
    (zone / 'temp').write_text('45000\n')
    (zone / 'type').write_text('soc\n')
    with mock.patch.object(watchdog, 'PROC', root / 'proc'), mock.patch.object(watchdog, 'SYS', root / 'sys'):
        yield SimpleNamespace(results=tmp_path / 'results', tmp=tmp_path, proc=root / 'proc')


def program(code):
    return [sys.executable, '-c', code]


def marker_program(path, code=''):
    """A command whose only trace of having started is the file it creates."""
    return program(f'open({str(path)!r}, "w").close()\n' + code)


def passed_baseline(results, boot=BOOT):
    results.mkdir(exist_ok=True)
    watchdog.write_json(results / 'baseline.json', {'stage': 'baseline', 'status': 'pass', 'boot_id': boot})


def launch_lines(results, stage, plan):
    """Run ``launch <stage>`` with ``plan`` on stdin; (exit code, stdout lines).

    A dict plan gets ``results`` as its output; raw text goes to stdin as it is.
    """
    text = plan if isinstance(plan, str) else json.dumps({**plan, 'output': str(results)})
    printed = io.StringIO()
    with mock.patch.object(sys, 'stdin', io.StringIO(text)), contextlib.redirect_stdout(printed):
        code = launcher.main(['launch', stage])
    return code, printed.getvalue().strip().splitlines()


def envelope(code, line):
    """The reply envelope ``line``, checked against the exit code by the host's one parser."""
    return scenario_reply(line.encode(), code, 'dut-launch')


def launch(results, stage, plan):
    """Like ``launch_lines``; (exit code, reply envelope)."""
    code, lines = launch_lines(results, stage, plan)
    return code, envelope(code, lines[-1])


def files(directory):
    return sorted(str(path.relative_to(directory)) for path in directory.rglob('*')) if directory.exists() else []


def document(results, stage='cpu'):
    return json.loads((results / (stage + '.json')).read_text())


def test_plan_above_the_hard_ceiling_is_refused_before_anything_runs(dut):
    passed_baseline(dut.results)
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': marker_program(marker), 'timeout_seconds': 36000}])
    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 2
    assert reply['value']['status'] == 'refused'
    assert 'ceiling' in reply['error']
    assert files(dut.results) == ['baseline.json']
    assert not marker.exists()


def _ceiling_plan(timeouts, budget=None):
    """A memory plan whose commands have ``timeouts`` (distinct owned logs) and ``budget``."""
    logs = ('memory-stress.log', 'memory.log')
    return command_plan([{'argv': program('pass'), 'timeout_seconds': timeout, 'log': log}
                         for timeout, log in zip(timeouts, logs)], budget=budget)


# The plan's bound at the 600 s ceiling: a command's timeout, the sum of two, or the budget.
CEILING_PLANS = {
    'one-command-600': (_ceiling_plan([600]), None),
    'one-command-600.5': (_ceiling_plan([600.5]), 'Command plan bound 600.5 s exceeds the 600 s ceiling'),
    'two-commands-600': (_ceiling_plan([300, 300]), None),
    'two-commands-601': (_ceiling_plan([300, 301]), 'Command plan bound 601 s exceeds the 600 s ceiling'),
    'budget-600': (_ceiling_plan([None, None], budget=600), None),
    'budget-601': (_ceiling_plan([None, None], budget=601), 'Command plan bound 601 s exceeds the 600 s ceiling'),
}


@pytest.mark.parametrize('case', list(CEILING_PLANS))
def test_the_hard_ceiling_holds_at_600_seconds(tmp_path, case):
    plan, refusal = CEILING_PLANS[case]
    request = json.dumps({**plan, 'output': str(tmp_path / 'results')})
    with mock.patch.object(sys, 'stdin', io.StringIO(request)):
        if refusal is None:
            assert len(launcher.read_plan('memory')['commands']) == len(plan['commands'])
        else:
            with pytest.raises(watchdog.Refused) as error:
                launcher.read_plan('memory')
            assert str(error.value) == refusal


def _valid_plan(output):
    return {**command_plan([{'argv': program('pass'), 'timeout_seconds': 5}]), 'output': output}


def _with_command(output, **changes):
    plan = _valid_plan(output)
    plan['commands'][0].update(changes)
    return json.dumps(plan)


INVALID_PLANS = {
    'unknown-plan-key': (lambda output: json.dumps({**_valid_plan(output), 'shell': True}), 'unknown keys'),
    'unknown-command-key': (lambda output: _with_command(output, shell=True), 'unknown keys'),
    'empty-argv': (lambda output: _with_command(output, argv=[]), 'argv'),
    'log-outside-results': (lambda output: _with_command(output, log='../x.log'), 'log'),
    'log-not-starting-with-stage': (lambda output: _with_command(output, log='memory.log'), 'log'),
    # Traversal that starts with the stage name.
    'log-traversal-after-the-stage': (lambda output: _with_command(output, log='cpu/../x.log'), 'log'),
    'log-deep-traversal-after-the-stage': (lambda output: _with_command(output, log='cpu/../../etc/x'), 'log'),
    'result-traversal-in-the-suffix': (lambda output: _with_command(output, result='cpu-../x.json'), 'result'),
    # Not a file the stage owns (_watchdog.STAGE_FILES): a longer name, an empty suffix, another extension.
    'log-sharing-only-a-prefix': (lambda output: _with_command(output, log='cpuinfo.log'), 'log'),
    'log-with-an-empty-suffix': (lambda output: _with_command(output, log='cpu-.log'), 'log'),
    'log-with-another-extension': (lambda output: _with_command(output, log='cpu-a.txt'), 'log'),
    'log-hidden': (lambda output: _with_command(output, log='.cpu.log'), 'log'),
    'result-is-the-stage-file': (lambda output: _with_command(output, result='cpu.json'), 'result'),
    'log-is-the-stage-file': (lambda output: _with_command(output, log='cpu.json'), 'log'),
    # One file, two writers.
    'two-commands-with-the-default-log': (
        lambda output: json.dumps({**command_plan([{'argv': program('pass'), 'timeout_seconds': 1}] * 2),
                                   'output': output}), 'twice'),
    # What execve cannot take is refused here, not left to fail as an error at start.
    'env-name-with-equals': (lambda output: _with_command(output, env={'A=B': 'x'}), 'env'),
    'env-empty-name': (lambda output: _with_command(output, env={'': 'x'}), 'env'),
    'env-value-with-nul': (lambda output: _with_command(output, env={'A': 'x\x00y'}), 'env'),
    'unset-env-name-with-equals': (lambda output: _with_command(output, unset_env=['A=B']), 'unset_env'),
    'relative-cwd': (lambda output: _with_command(output, cwd='relative'), 'cwd'),
    'cwd-not-text': (lambda output: _with_command(output, cwd=5), 'cwd'),
    'cwd-with-nul': (lambda output: _with_command(output, cwd='/tmp\x00x'), 'cwd'),
    'null-timeout-without-budget': (lambda output: _with_command(output, timeout_seconds=None), 'budget_seconds'),
    'nine-commands': (lambda output: json.dumps({**command_plan([{'argv': program('pass'), 'timeout_seconds': 1}] * 9),
                                                 'output': output}), 'commands'),
    # Valid JSON: only its size breaks a rule.
    'oversized-plan': (lambda output: json.dumps(_valid_plan(output)) + ' ' * launcher.MAX_PLAN_BYTES, 'bytes'),
    'not-json': (lambda output: '{"commands": [', 'not valid JSON'),
    # Far below the size cap, far above the decoder's recursion limit.
    'deeply-nested': (lambda output: '{"commands": ' + '[' * 20000 + ']' * 20000 + '}', 'RecursionError'),
    'top-level-array': (lambda output: json.dumps([_valid_plan(output)]), 'JSON object'),
    'top-level-number': (lambda output: '1e999', 'JSON object'),
    # Python refuses to convert integers of more than 4300 digits.
    'huge-integer': (lambda output: json.dumps(_valid_plan(output)).replace('"timeout_seconds": 5',
                                                                            '"timeout_seconds": ' + '9' * 5000),
                     'not valid JSON'),
    'infinite-budget': (lambda output: json.dumps(_valid_plan(output))[:-1] + ', "budget_seconds": 1e999}',
                        'budget_seconds'),
}


@pytest.mark.parametrize('case', list(INVALID_PLANS))
def test_invalid_plans_are_refused(dut, case):
    build, reason = INVALID_PLANS[case]
    passed_baseline(dut.results)
    code, reply = launch(dut.results, 'cpu', build(str(dut.results)))
    assert code == 2
    assert reply['value']['status'] == 'refused'
    assert reason in reply['error']
    assert files(dut.results) == ['baseline.json']


@pytest.mark.parametrize('errors', ['strict', 'surrogateescape'])
def test_plan_that_is_not_utf8_is_refused(dut, errors):
    # A UTF-8 stdin decodes strictly; under the C locale Python reads stdin with surrogateescape.
    passed_baseline(dut.results)
    raw = json.dumps(_valid_plan(str(dut.results))).encode().replace(b'"monitored"', b'"\xffmonitored"')
    stdin = io.TextIOWrapper(io.BytesIO(raw), encoding='utf-8', errors=errors)
    printed = io.StringIO()
    with mock.patch.object(sys, 'stdin', stdin), contextlib.redirect_stdout(printed):
        code = launcher.main(['launch', 'cpu'])
    reply = json.loads(printed.getvalue().strip().splitlines()[-1])
    assert code == 2
    assert reply['value']['status'] == 'refused' and 'not valid JSON' in reply['error'], reply
    assert files(dut.results) == ['baseline.json']


@pytest.mark.parametrize('stage', ['baseline', 'final-check', 'storage', 'storage-removable',
                                   'storage-after-reboot', 'selftests', 'collect',
                                   # A prefix of a file another stage writes, or of another stage's files.
                                   'base', 'final', 't', 'telemetry', 'history', 'selftest', 'storage-x', 'network',
                                   'cp', 'memory-stress', 'kernel-events', 'new-dmesg'])
def test_reserved_stage_names_are_refused(dut, stage):
    passed_baseline(dut.results)
    existing = dut.results / (stage + '.json')
    if stage != 'baseline':
        watchdog.write_json(existing, {'stage': stage, 'status': 'pass'})
    before = existing.read_text()
    marker = dut.tmp / 'started'
    code, reply = launch(dut.results, stage, command_plan([{'argv': marker_program(marker), 'timeout_seconds': 5}]))
    assert code == 2
    assert reply['value']['status'] == 'refused'
    assert existing.read_text() == before
    assert not (dut.results / 'history').exists()
    assert not marker.exists()


def test_monitored_stage_requires_a_passed_baseline_with_the_same_boot_id(dut):
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': marker_program(marker), 'timeout_seconds': 5}])
    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 1
    assert reply['value']['status'] == 'error'
    assert 'baseline' in reply['error']
    assert not marker.exists()

    passed_baseline(dut.results, boot='boot-before-a-reboot')
    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 1
    assert 'boot_id' in reply['value']['telemetry']['error']
    assert not marker.exists()


def test_first_sample_precedes_the_load_and_rows_repeat_every_sample_period(dut):
    passed_baseline(dut.results)
    plan = command_plan([{'argv': program('import time; time.sleep(0.5)'), 'timeout_seconds': 5}])
    with mock.patch.object(watchdog, 'SAMPLE_SECONDS', 0.05):
        code, reply = launch(dut.results, 'cpu', plan)
    assert code == 0, reply
    with (dut.results / 'telemetry.csv').open() as handle:
        rows = [row for row in csv.DictReader(handle) if row['stage'] == 'cpu' and row['kind'] == 'temperature']
    assert len(rows) >= 4
    first = dt.datetime.fromisoformat(rows[0]['timestamp_utc'])
    assert first <= dt.datetime.fromisoformat(document(dut.results)['started_at'])


def test_each_command_is_bounded_by_its_own_wall_clock(dut):
    passed_baseline(dut.results)
    pidfile = dut.tmp / 'sleeper.pid'
    sleeper = program('import os, signal, time\n'
                      'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
                      f'open({str(pidfile)!r}, "w").write(str(os.getpid()))\n'
                      'time.sleep(30)\n')
    pid = None
    try:
        started = time.monotonic()
        code, reply = launch(dut.results, 'cpu', command_plan([{'argv': sleeper, 'timeout_seconds': 0.3}]))
        elapsed = time.monotonic() - started
        pid = int(pidfile.read_text())
        assert code == 1
        assert reply['value']['status'] == 'timeout'
        assert elapsed < 5
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_shared_budget_bounds_the_commands_together_and_is_recorded(dut):
    passed_baseline(dut.results)
    plan = command_plan([{'argv': program('import time; time.sleep(0.2)'), 'timeout_seconds': 2,
                          'log': 'memory-stress.log', 'result': 'memory-stress.json'},
                         {'argv': program('pass'), 'timeout_seconds': None}], budget=3)
    code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    stage = document(dut.results, 'memory')
    assert stage['budget_seconds'] == 3
    # The second command gets what the first left of the budget.
    assert 0 < stage['timeout_seconds'] <= 3 - 0.2

    plan = command_plan([{'argv': program('import time; time.sleep(1)'), 'timeout_seconds': 2}], budget=0.5)
    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 1
    assert reply['value']['status'] == 'timeout'
    # Stopped at the budget, not after the command's own 1 s run.
    assert reply['value']['duration_seconds'] < 1


def test_budget_overrun_after_the_last_command_times_the_stage_out(dut):
    passed_baseline(dut.results)
    real = watchdog.terminate_group

    def slow_cleanup(process, grace=2.0):
        # Each command passed within its share; cleaning up afterwards takes the stage past its budget.
        real(process, grace)
        time.sleep(1.2)

    plan = command_plan([{'argv': program('pass'), 'timeout_seconds': None}], budget=1)
    with mock.patch.object(watchdog, 'terminate_group', slow_cleanup):
        code, reply = launch(dut.results, 'cpu', plan)
    assert code == 1
    assert reply['value']['status'] == 'timeout'
    assert reply['error'] == 'Stage cpu exceeded its 1 s budget'
    assert [row['status'] for row in reply['steps']] == ['passed']


@pytest.fixture
def stop_cleared():
    """STOP is module state of the shared _watchdog module: no test may leave it set."""
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()
    yield
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()


def test_stop_requested_during_the_final_sample_interrupts_the_stage(dut, stop_cleared):
    passed_baseline(dut.results)
    real = watchdog.Monitor.__exit__

    def final_sample_then_signal(monitor, *exc_info):
        real(monitor, *exc_info)
        # A SIGTERM that arrives while the last telemetry sample is taken, after every command passed.
        watchdog.stop_requested(signal.SIGTERM, None)

    with mock.patch.object(watchdog.Monitor, '__exit__', final_sample_then_signal):
        code, reply = launch(dut.results, 'cpu', command_plan([{'argv': program('pass'), 'timeout_seconds': 5}]))
    assert code == 1
    assert reply['value']['status'] == 'interrupted'
    assert reply['error'] == f'Runner interrupted by signal {int(signal.SIGTERM)}'
    assert [row['status'] for row in reply['steps']] == ['passed']
    assert document(dut.results)['status'] == 'interrupted'


def test_a_stop_left_by_an_earlier_in_process_call_does_not_interrupt_the_next(dut, stop_cleared):
    passed_baseline(dut.results)
    # The golden run and these tests call main() repeatedly in one process; an earlier call was signalled.
    watchdog.stop_requested(signal.SIGTERM, None)
    code, reply = launch(dut.results, 'cpu', command_plan([{'argv': program('pass'), 'timeout_seconds': 5}]))
    assert code == 0, reply
    assert reply['value']['status'] == 'pass'


def test_stage_document_carries_the_last_command_argv_and_whole_stage_duration(dut):
    passed_baseline(dut.results)
    first = program('import time; time.sleep(0.3)')
    second = program('print("x" * 64)')
    plan = command_plan([{'argv': first, 'timeout_seconds': 5, 'log': 'memory-stress.log',
                          'result': 'memory-stress.json'},
                         {'argv': second, 'timeout_seconds': 5, 'return_output': True}])
    # A capped output makes the reply carry output and truncated, which the document must not.
    with mock.patch.object(launcher, 'OUTPUT_LIMIT_BYTES', 16):
        code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    stage = document(dut.results, 'memory')
    earlier = json.loads((dut.results / 'memory-stress.json').read_text())
    assert stage['argv'] == second
    assert earlier['argv'] == first
    assert stage['duration_seconds'] >= earlier['duration_seconds']
    assert not {'steps', 'output', 'truncated'} & set(stage)
    assert reply['value']['output'] and reply['value']['truncated'] is True
    assert reply['steps'] == [{'title': shlex.join(first), 'status': 'passed'},
                              {'title': shlex.join(second), 'status': 'passed'}]


def test_failing_second_command_is_a_failed_step_after_a_passed_one(dut):
    passed_baseline(dut.results)
    first, second = program('pass'), program('raise SystemExit(3)')
    plan = command_plan([{'argv': first, 'timeout_seconds': 5, 'log': 'memory-stress.log'},
                         {'argv': second, 'timeout_seconds': 5}])
    code, reply = launch(dut.results, 'memory', plan)
    assert code == 1
    assert reply['value']['status'] == 'error'
    assert [row['status'] for row in reply['steps']] == ['passed', 'failed']
    assert [row['title'] for row in reply['steps']] == [shlex.join(first), shlex.join(second)]
    assert 'exited 3' in reply['steps'][1]['error']
    assert 'error' not in reply['steps'][0]


def test_unset_env_removes_a_variable_from_the_command_environment(dut):
    passed_baseline(dut.results)
    probe = program('import os; print(os.environ.get("FONE_PLAN_PROBE"))')
    with mock.patch.dict(os.environ, {'FONE_PLAN_PROBE': 'present'}):
        _, kept = launch(dut.results, 'cpu', command_plan([
            {'argv': probe, 'timeout_seconds': 5, 'return_output': True, 'env': {'FONE_OTHER': '1'}}]))
        _, removed = launch(dut.results, 'cpu', command_plan([
            {'argv': probe, 'timeout_seconds': 5, 'return_output': True, 'env': {'FONE_OTHER': '1'},
             'unset_env': ['FONE_PLAN_PROBE']}]))
    assert kept['value']['output']['cpu.log'].strip() == 'present'
    assert removed['value']['status'] == 'pass', removed
    assert removed['value']['output']['cpu.log'].strip() == 'None'


def test_returned_output_is_capped_and_flagged_truncated(dut):
    passed_baseline(dut.results)
    plan = command_plan([{'argv': program('import sys; sys.stdout.write("y" * 64)'), 'timeout_seconds': 5,
                          'return_output': True}])
    with mock.patch.object(launcher, 'OUTPUT_LIMIT_BYTES', 16):
        code, reply = launch(dut.results, 'cpu', plan)
    assert code == 0, reply
    assert len(reply['value']['output']['cpu.log']) == 16
    assert reply['value']['truncated'] is True

    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 0, reply
    assert reply['value']['output']['cpu.log'] == 'y' * 64
    assert 'truncated' not in reply['value']


def test_max_temp_mc_is_a_plan_field_that_stops_the_load(dut):
    passed_baseline(dut.results)
    marker = dut.tmp / 'started'
    command = {'argv': marker_program(marker), 'timeout_seconds': 5}
    code, reply = launch(dut.results, 'cpu', command_plan([command], max_temp_mc=1000))
    assert code == 1
    assert 'Thermal limit' in reply['value']['telemetry']['error']
    assert not marker.exists()

    code, reply = launch(dut.results, 'cpu', command_plan([command]))
    assert code == 0, reply
    assert reply['value']['telemetry']['error'] is None
    assert marker.exists()


@pytest.mark.parametrize('argv', [[], ['launch'], ['launch', 'cpu', 'extra'], ['run', 'cpu']],
                         ids=['no-word', 'no-stage', 'extra-word', 'unknown-action'])
def test_launch_takes_exactly_one_stage_word(dut, argv):
    # The thermal limit and the output come in the plan; no option or extra word is taken.
    passed_baseline(dut.results)
    marker = dut.tmp / 'started'
    plan = {**command_plan([{'argv': marker_program(marker), 'timeout_seconds': 5}]), 'output': str(dut.results)}
    printed = io.StringIO()
    with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(plan))), contextlib.redirect_stdout(printed):
        code = launcher.main(argv)
    reply = json.loads(printed.getvalue().strip().splitlines()[-1])
    assert code == 2
    assert reply['value']['status'] == 'refused' and reply['error'] == 'usage: launcher.py launch <stage>'
    assert not marker.exists()
    assert files(dut.results) == ['baseline.json']


@pytest.mark.parametrize('output', [None, 'results', '{results}/../results', '{results}/./cpu', '{results}/',
                                    '{results}\x00x', 5],
                         ids=['missing', 'relative', 'dot-dot', 'dot', 'trailing-slash', 'nul', 'not-text'])
def test_output_must_be_an_absolute_normalised_path(dut, monkeypatch, output):
    # The output directory reaches a process under sudo: it is refused whole, never resolved or created.
    passed_baseline(dut.results)
    monkeypatch.chdir(dut.tmp)
    before = files(dut.tmp)
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': marker_program(marker), 'timeout_seconds': 5}])
    if output is not None:
        plan['output'] = output.format(results=dut.results) if isinstance(output, str) else output
    code, reply = launch(dut.results, 'cpu', json.dumps(plan))
    assert code == 2
    assert reply['value']['status'] == 'refused'
    assert reply['error'] == 'Request output must be an absolute normalised path'
    assert not marker.exists()
    assert files(dut.tmp) == before


def test_host_verdict_is_recorded_in_the_stage_document(dut):
    passed_baseline(dut.results)
    plan = command_plan([{'argv': program('pass'), 'timeout_seconds': 5}], host_verdict='memtester')
    code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    assert document(dut.results, 'memory')['host_verdict'] == 'memtester'


def test_plain_run_needs_no_baseline_and_writes_nothing_into_results(dut):
    dut.results.mkdir()
    argv = program('print("plain output")')
    plan = command_plan([{'argv': argv, 'timeout_seconds': 5, 'return_output': True}], monitored=False)
    code, reply = launch(dut.results, 'cpu', plan)
    assert code == 0, reply
    assert files(dut.results) == []
    assert reply['value']['argv'] == argv
    assert reply['value']['returncode'] == 0
    assert reply['value']['output']['cpu.log'].strip() == 'plain output'
    assert 'telemetry' not in reply['value']


def test_repeated_stage_rotates_its_earlier_files_into_history(dut):
    passed_baseline(dut.results)
    plan = command_plan([{'argv': program('print("first run")'), 'timeout_seconds': 5}])
    assert launch(dut.results, 'cpu', plan)[0] == 0
    plan = command_plan([{'argv': program('print("second run")'), 'timeout_seconds': 5}])
    assert launch(dut.results, 'cpu', plan)[0] == 0
    rotated = list((dut.results / 'history').iterdir())
    assert len(rotated) == 1
    assert rotated[0].name.startswith('cpu-') and rotated[0].name[len('cpu-'):].isdigit()
    assert {'cpu.json', 'cpu.log'} <= {path.name for path in rotated[0].iterdir()}
    assert (rotated[0] / 'cpu.log').read_text().strip() == 'first run'
    assert (dut.results / 'cpu.log').read_text().strip() == 'second run'


def test_plan_field_names_do_not_match_the_redaction_key(dut):
    passed_baseline(dut.results)
    command = {'argv': program('print("z" * 64)'), 'timeout_seconds': 5, 'log': 'memory-stress.log',
               'result': 'memory-stress.json', 'env': {}, 'unset_env': [], 'cwd': None, 'return_output': True,
               'ready_tcp_port': None}
    plan = {**command_plan([command], budget=10, max_temp_mc=90000, host_verdict='stress-ng'),
            'output': str(dut.results)}
    with mock.patch.object(launcher, 'OUTPUT_LIMIT_BYTES', 16):
        code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    assert set(command) == launcher.COMMAND_KEYS
    assert set(plan) == launcher.PLAN_KEYS
    assert {'output', 'truncated', 'host_verdict', 'budget_seconds'} <= set(reply['value'])
    assert set(reply) == {*ENVELOPE_KEYS} and reply['steps']
    keys = {*plan, *command, *reply, *reply['value'], *reply['diagnostics'], *reply['diagnostics']['lease'],
            *(key for row in reply['steps'] for key in row), *reply['value']['output']}
    assert [key for key in keys if SENSITIVE_KEY.search(key)] == []


# /proc/net/tcp{,6} as the kernel prints them: a header, then one socket per row with
# local_address and rem_address as hex address:port and st the state (0A LISTEN, 01 ESTABLISHED).
TCP_HEADER = ('  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n')
TCP_TAIL = ' 00000000:00000000 00:00000000 00000000     0        0 4242 1 0000000000000000 100 0 0 10 0\n'
ANY6 = '0' * 32


def tcp_row(local, remote, state):
    return f'   0: {local} {remote} {state}' + TCP_TAIL


def tcp_table(proc, name, *rows):
    (proc / 'net').mkdir(exist_ok=True)
    (proc / 'net' / name).write_text(TCP_HEADER + ''.join(rows))


READY = json.dumps({'event': 'ready', 'port': 5207})


def ready_plan(argv, port=5207):
    return command_plan([{'argv': argv, 'timeout_seconds': 5, 'ready_tcp_port': port}])


def listens_while_running(proc, name, row, code='import time; time.sleep(0.3)'):
    """A command that lists ``row`` in the fake /proc/net/<name> once it has started, then runs ``code``."""
    table = proc / 'net' / name
    return program(f'open({str(table)!r}, "w").write({TCP_HEADER + row!r})\n' + code)


def test_ready_line_is_printed_once_the_port_listens(dut):
    passed_baseline(dut.results)
    tcp_table(dut.proc, 'tcp')
    # Bound to one address (127.0.0.1): only the port is compared.
    listener = listens_while_running(dut.proc, 'tcp', tcp_row('0100007F:1457', '00000000:0000', '0A'))
    code, lines = launch_lines(dut.results, 'cpu', ready_plan(listener))
    assert code == 0, lines
    assert lines[:-1] == [READY]
    reply = envelope(code, lines[-1])
    assert reply['value']['stage'] == 'cpu' and reply['value']['status'] == 'pass'


def test_ready_line_is_also_found_in_tcp6(dut):
    passed_baseline(dut.results)
    # No tcp file at all; the listener is on :: in tcp6.
    (dut.proc / 'net').mkdir()
    listener = listens_while_running(dut.proc, 'tcp6', tcp_row(ANY6 + ':1457', ANY6 + ':0000', '0A'))
    code, lines = launch_lines(dut.results, 'cpu', ready_plan(listener))
    assert code == 0, lines
    assert lines[:-1] == [READY]


@pytest.mark.parametrize('table', ['tcp', 'tcp6'])
def test_a_port_that_already_listens_is_refused_before_the_command_starts(dut, table):
    passed_baseline(dut.results)
    # Another socket holds the port (a leaked server, a product service): its readiness is not ours.
    local = ('0100007F' if table == 'tcp' else ANY6) + ':1457'
    tcp_table(dut.proc, table, tcp_row(local, local[:-4] + '0000', '0A'))
    marker = dut.tmp / 'started'
    code, lines = launch_lines(dut.results, 'cpu', ready_plan(marker_program(marker)))
    assert code == 1, lines
    assert len(lines) == 1
    reply = envelope(code, lines[0])
    assert reply['value']['status'] == 'error'
    assert reply['error'] == 'TCP port 5207 already listens before ' + sys.executable + ' starts'
    assert reply['steps'] == [{'title': shlex.join(marker_program(marker)), 'status': 'failed',
                               'error': reply['error']}]
    assert not marker.exists()
    assert document(dut.results)['status'] == 'error'


def test_no_ready_line_without_a_listener(dut):
    passed_baseline(dut.results)
    tcp_table(dut.proc, 'tcp',
              tcp_row('0100007F:1457', '0100007F:9C40', '01'),
              tcp_row('0100007F:9C40', '0100007F:1457', '01'),
              tcp_row('00000000:1458', '00000000:0000', '0A'))
    tcp_table(dut.proc, 'tcp6', tcp_row(ANY6 + ':1457', ANY6 + ':0000', '06'))
    plan = ready_plan(program('print("own result")'))
    plan['commands'][0]['return_output'] = True
    code, lines = launch_lines(dut.results, 'cpu', plan)
    assert code == 0, lines
    assert len(lines) == 1
    reply = envelope(code, lines[0])
    assert reply['value']['status'] == 'pass' and reply['value']['returncode'] == 0
    assert reply['value']['output']['cpu.log'].strip() == 'own result'


@pytest.mark.parametrize('port', [0, 65536, -1, True, '5207', 5207.0])
def test_ready_tcp_port_out_of_range_is_refused(dut, port):
    passed_baseline(dut.results)
    marker = dut.tmp / 'started'
    code, lines = launch_lines(dut.results, 'cpu', ready_plan(marker_program(marker), port))
    assert code == 2
    reply = envelope(code, lines[-1])
    assert reply['value']['status'] == 'refused' and 'ready_tcp_port' in reply['error']
    assert len(lines) == 1
    assert not marker.exists()


def test_no_ready_line_for_a_port_seen_only_after_the_command_ended(dut):
    passed_baseline(dut.results)
    tcp_table(dut.proc, 'tcp')
    real = subprocess.Popen

    def exited(*args, **kwargs):
        # The command has listed the port and ended before the launcher first looks at it:
        # whatever listens now is not a running server of this command.
        process = real(*args, **kwargs)
        process.wait(timeout=5)
        return process

    listener = listens_while_running(dut.proc, 'tcp', tcp_row('00000000:1457', '00000000:0000', '0A'), code='')
    with mock.patch.object(watchdog.subprocess, 'Popen', exited):
        code, lines = launch_lines(dut.results, 'cpu', ready_plan(listener))
    assert launcher.listening(5207)
    assert code == 0, lines
    assert len(lines) == 1
    assert envelope(code, lines[0])['value']['status'] == 'pass'


def test_ready_line_is_seen_while_the_command_runs(dut):
    passed_baseline(dut.results)
    tcp_table(dut.proc, 'tcp')
    table = dut.proc / 'net/tcp'
    # The port listens for 0.5 s in the middle of the run and is gone before the command ends,
    # so only a check made while the command runs can see it.
    listener = program('import time\n'
                       'time.sleep(0.2)\n'
                       f'open({str(table)!r}, "w").write({TCP_HEADER + tcp_row("00000000:1457", "00000000:0000", "0A")!r})\n'
                       'time.sleep(0.5)\n'
                       f'open({str(table)!r}, "w").write({TCP_HEADER!r})\n'
                       'time.sleep(0.2)\n')
    code, lines = launch_lines(dut.results, 'cpu', ready_plan(listener))
    assert code == 0, lines
    assert lines[:-1] == [READY]
