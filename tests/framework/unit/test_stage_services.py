"""SC1: what each stage gets from the shared stage services, stated once and checked on the scenario files.

STAGE_TABLE has one row per stage the host runs. Its cells are the baseline gate, the
telemetry monitor, history rotation, the group kill on a stop, the stage file and the
statuses the host maps to an exception. Every test runs the row's scenario file in-process
on the golden adapter's fake DUT (device_stages.StageRoot, the dispatch the golden Nightly
uses) and checks the cell against what the stage did. A cell that does not apply names the
reason, and the test checks what the stage does instead. A stage the code gains without a
row fails test_every_stage_has_a_row.
"""
import hashlib
import json
import re
import shutil
import signal
import threading
import time
from types import SimpleNamespace

from unittest.mock import Mock, patch

import pytest

from fone_testing.domains.storage.operations import STORAGE_REFERENCE
from fone_testing.platforms.linux.tools import LAUNCH_GUARD, Iperf3, Memtester, StressNg
from fone_testing.platforms.linux.scenarios import Scenarios
from fone_testing.platforms.linux.workloads import STAGES, Workloads, _reply_options, command_plan
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from tests.framework.fakes import device_stages, scenario_loader
from tests.framework.fakes.device_stages import StageRoot, reap, recorded, stubborn_load
from tests.framework.fakes.frozen.nightly import BOOT_BEFORE, THERMAL_ZONE
from tests.framework.fakes.frozen.signal_tools import alive
from tests.framework.fakes.local_dut import RecordingReporting
from tests.framework.fakes.scenario_shell import split_guarded
from tests.framework.fakes.workload_bundle import fake_bundle
from tests.framework.unit.test_tools import printed

watchdog = scenario_loader.load('_watchdog')
launcher = scenario_loader.load('launcher')
health = scenario_loader.load('health')
storage = scenario_loader.load('storage')
kselftest = scenario_loader.load('kselftest')

SELFTEST = kselftest.SELFTESTS[0]
# The UFS filesystem the frozen findmnt reports for every path outside the fake card.
UFS_UUID, UFS_FSROOT = '11111111-1111-1111-1111-111111111111', '/@linux'
# D-02 thresholds of the bench's stages experiment.
LOAD_GONE_SECONDS, STAGE_EXIT_SECONDS = 2.5, 5


def nothing(stages):
    return {}


def ufs(stages):
    # The host's request, at 1 MiB.
    return {'size_mib': 1, 'timeout': 60, 'retain_reference': True, 'reference_name': STORAGE_REFERENCE}


def removable(stages):
    return {'storage_root': str(stages.root / 'sd')}


def after_reboot(stages):
    """A retained 1 MiB reference as the storage stage leaves it, and the request that checks it on this boot."""
    stages.results.mkdir(exist_ok=True)
    reference = stages.results / STORAGE_REFERENCE
    if not reference.exists():
        reference.write_bytes(bytes(1024 * 1024))
    return {'expected_boot_id': BOOT_BEFORE, 'expected_uuid': UFS_UUID, 'expected_fsroot': UFS_FSROOT,
            'expected_sha256': hashlib.sha256(reference.read_bytes()).hexdigest(),
            'expected_inode': reference.lstat().st_ino, 'size_mib': 1, 'reference_name': STORAGE_REFERENCE}


def selftest(stages):
    # A binary a test replaced (StageRoot.tool) runs from the test's program directory.
    replaced = (stages.first_bin / SELFTEST).is_file()
    return {'selftest_dir': str(stages.first_bin if replaced else stages.remote / 'tools/selftests'), 'test': SELFTEST}


# Gate kinds.
PASSED_BASELINE = 'a passed baseline of this boot, read before any program starts'
CREATES_BASELINE = 'none: it is the baseline; a second one is refused without replace'
EXPECTED_BOOT = 'none: it runs after the planned reboot; only the host\'s expected boot id'
# Monitor kinds.
THREAD = 'the telemetry thread, every SAMPLE_SECONDS while the load runs'
ONE_SAMPLE = 'one sample under its own label, no thread and no telemetry key'
NO_MONITOR = 'none: no load runs, only a checksum of the retained file'
# Rotation kinds.
OWNED = 'its STAGE_FILES move into history/<stage>-<n>/ when <stage>.json exists'
OWN_COPIES = 'none: baseline keeps its own replace history, copies under history/<n>/'


def row(scenario, words, request, gate, monitor, rotation, stage_files, load, special):
    """One stage: ``stage_files`` maps each stage file to its status after a pass and after an interruption;
    ``special`` maps a condition to the exception the host raises (None: the stage passes)."""
    return SimpleNamespace(scenario=scenario, words=tuple(words), request=request, gate=gate, monitor=monitor,
                           rotation=rotation, stage_files=stage_files, load=load, special=special)


SAME = {'pass': 'pass', 'interrupted': 'interrupted'}
# Conditions every stage meets the same way: a refused request (exit 2) and the reply of a removable
# stage that found no card, which only the removable stage turns into a skip.
PLAIN = {'refused': Failure, 'missing_removable': Failure}
STAGE_TABLE = {
    'baseline': row('health', ['baseline'], nothing, CREATES_BASELINE, ONE_SAMPLE, OWN_COPIES,
                    {'baseline.json': SAME}, 'dmesg', {**PLAIN, 'missing_dependency': Failure}),
    'final-check': row('health', ['final-check'], nothing, PASSED_BASELINE, ONE_SAMPLE, OWNED,
                       {'final-check.json': SAME}, 'dmesg', {**PLAIN, 'missing_dependency': Failure}),
    'storage': row('storage', ['ufs'], ufs, PASSED_BASELINE, THREAD, OWNED, {'storage.json': SAME}, 'fio',
                   {**PLAIN, 'missing_dependency': LoadMonitoringFailed}),
    'storage-removable': row('storage', ['removable'], removable, PASSED_BASELINE, THREAD, OWNED,
                             {'storage-removable.json': SAME}, 'fio',
                             {**PLAIN, 'missing_removable': RemovableStorageUnavailable,
                              'missing_dependency': LoadMonitoringFailed}),
    # missing_dependency does not apply: without a monitor the stage needs no thermal sensor.
    'storage-after-reboot': row('storage', ['after-reboot'], after_reboot, EXPECTED_BOOT, NO_MONITOR, OWNED,
                                {'storage-after-reboot.json': SAME}, 'sha256sum',
                                {**PLAIN, 'missing_dependency': None}),
    # One binary per request, as the host runs them: its attempt file carries the stage's status, the
    # aggregate stays incomplete until all four passed and fails with any attempt that did not.
    'selftests': row('kselftest', ['run'], selftest, PASSED_BASELINE, THREAD, OWNED,
                     {'selftest-attempts/' + SELFTEST.replace('/', '-') + '.json': SAME,
                      'selftests.json': {'pass': 'incomplete', 'interrupted': 'fail'}}, SELFTEST,
                     {**PLAIN, 'missing_dependency': LoadMonitoringFailed}),
    # The launch stages, with the plans the host builds.
    'cpu': row('launcher', ['launch', 'cpu'], lambda stages: command_plan([StressNg().cpu(120)]), PASSED_BASELINE,
               THREAD, OWNED, {'cpu.json': SAME}, 'stress-ng', {**PLAIN, 'missing_dependency': LoadMonitoringFailed}),
    'memory': row('launcher', ['launch', 'memory'],
                  lambda stages: command_plan([StressNg().vm(), Memtester().check()], budget=60,
                                              host_verdict='memtester'),
                  PASSED_BASELINE, THREAD, OWNED, {'memory.json': SAME}, 'stress-ng',
                  {**PLAIN, 'missing_dependency': LoadMonitoringFailed}),
    'network-server': row('launcher', ['launch', 'network-server'],
                          lambda stages: command_plan([Iperf3().server('10.0.2.10')], host_verdict='iperf3-server'),
                          PASSED_BASELINE, THREAD, OWNED, {'network-server.json': SAME}, 'iperf3',
                          {**PLAIN, 'missing_dependency': LoadMonitoringFailed}),
}
ROWS = list(STAGE_TABLE)


@pytest.fixture(autouse=True)
def stop_cleared():
    """STOP is module state of the shared _watchdog: a stop sent here must not reach a later test."""
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()
    yield
    watchdog.STOP.clear()
    watchdog.STOP_SIGNALS.clear()


def start(tmp_path, stage):
    """A fresh fake DUT, with the passed baseline the row's gate asks for."""
    stages = StageRoot(tmp_path / 'stage-root')
    if STAGE_TABLE[stage].gate == PASSED_BASELINE:
        stages.baseline()
    return stages


def run(stages, stage, request=None, patches=()):
    row = STAGE_TABLE[stage]
    return stages.run(row.scenario, row.words, row.request(stages) if request is None else request, patches)


def raised(stage, code, reply):
    """The exception the host raises for this envelope at exit ``code`` (None when it raises nothing).

    The envelope goes through the real parser with the options ``Workloads._stage`` gives it.
    """
    context = SimpleNamespace(reporting=None)
    try:
        Workloads(context)._replied(stage, lambda: Scenarios(context).reply(
            json.dumps(reply).encode(), code, 'dut-' + stage, **_reply_options(stage)))
    except Failure as exc:
        return exc
    return None


def judged(stage, code, reply):
    """The type of ``raised``'s exception (None when it raises nothing)."""
    exc = raised(stage, code, reply)
    return None if exc is None else type(exc)


def top(results):
    """results/ at the top: name -> bytes (None for a directory)."""
    if not results.exists():
        return {}
    return {path.name: path.read_bytes() if path.is_file() else None for path in results.iterdir()}


def kept(name):
    """Never owned by a stage: shared by every stage, kept across attempts, or the retained reference."""
    return (name in ('telemetry.csv', 'history', 'selftest-attempts', STORAGE_REFERENCE)
            or name.startswith('selftest-') and name.endswith('.log'))


def sample_sets(results, stage):
    """The telemetry samples of ``stage``: one timestamp per sample."""
    path = results / 'telemetry.csv'
    if not path.exists():
        return []
    rows = [line.split(',') for line in path.read_text().splitlines()[1:]]
    return sorted({columns[0] for columns in rows if columns[1] == stage})


def test_every_stage_has_a_row():
    # Each stage the host runs, as its scenario files define them and the host table names them.
    defined = {*health.ACTIONS, *storage.STAGES.values(), 'selftests', *launcher.LAUNCH_STAGES}
    assert set(STAGE_TABLE) == defined == set(STAGES) | set(launcher.LAUNCH_STAGES)
    # Every stage but baseline owns its files by the exact table; the golden adapter launches the same stages.
    assert set(watchdog.STAGE_FILES) == set(STAGE_TABLE) - {'baseline'}
    assert device_stages.LAUNCH_STAGES == launcher.LAUNCH_STAGES


@pytest.mark.parametrize('stage', ROWS)
def test_the_table_is_the_code(stage):
    row = STAGE_TABLE[stage]
    if stage in STAGES:
        scenario, action, _options = STAGES[stage]
        assert (row.scenario, row.words) == (scenario, (action,))
    else:
        assert stage in launcher.LAUNCH_STAGES and (row.scenario, row.words) == ('launcher', ('launch', stage))
    if row.rotation == OWNED:
        # The stage file is the one whose presence starts the rotation, and the stage owns it.
        assert stage + '.json' in row.stage_files and watchdog.owned(stage, stage + '.json')
    else:
        assert stage not in watchdog.STAGE_FILES
    assert row.special['missing_removable'] is (RemovableStorageUnavailable if stage == 'storage-removable'
                                                else Failure)


# The envelope of a stage that passed.
PASSED = {'status': 'passed', 'value': {'status': 'pass'}, 'error': None, 'diagnostics': {}, 'steps': []}


@pytest.mark.parametrize('stage', ROWS)
def test_stage_scenarios_run_without_an_outer_timeout(stage):
    """D-04: no budget/kill_after around a stage: it would kill the process that owns the cleanup."""
    calls = []

    class Recorded(Exception):
        pass

    def scenarios_run(*args, **options):
        calls.append(options)
        return PASSED

    def command(*args, **options):
        calls.append(options)
        raise Recorded

    context = SimpleNamespace(remote='/var/tmp/fone-nightly-services', reporting=None,
                              dut=SimpleNamespace(scenarios=SimpleNamespace(run=scenarios_run, command=command)))
    if stage in STAGES:
        assert not {'budget', 'kill_after'} & set(STAGES[stage][2])
        Workloads(context)._stage(stage)
    else:
        plan = STAGE_TABLE[stage].request(None)
        Workloads(context)._stage(stage, commands=plan['commands'], budget=plan['budget_seconds'],
                                  host_verdict=plan['host_verdict'])
        # A server stage starts in the background on the same scenario command.
        with pytest.raises(Recorded), Workloads(context)._background(stage, plan['commands'], label='dut-' + stage,
                                                                      timeout=100):
            pass
    assert calls and all(options.get('budget') is None and options.get('kill_after') is None for options in calls)


# The launch options of each stage scenario: the bundle guard and the system interpreter for
# every stage that starts a bundle tool (P-01), and the private namespace that ends a mount the
# removable stage made itself (D-15). The golden adapter runs scenarios in-process and skips both.
STAGE_OPTIONS = {'baseline': {}, 'final-check': {}, 'storage': {'tools_path': True},
                 'storage-removable': {'tools_path': True, 'private_mount': True},
                 'storage-after-reboot': {'tools_path': True}, 'selftests': {'tools_path': True}}
SERVICES_REMOTE = '/var/tmp/fone-nightly-services'


@pytest.mark.parametrize('stage', sorted(STAGE_OPTIONS))
def test_each_stage_scenario_starts_behind_its_launch_options(tmp_path, stage):
    assert set(STAGE_OPTIONS) == set(STAGES)
    assert STAGES[stage][2] == STAGE_OPTIONS[stage]
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    ctx = RunContext(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                     tools_dir=str(tools)))
    ctx.remote = SERVICES_REMOTE
    ctx.shell.run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(PASSED).encode() + b'\n'))
    ctx.dut.workloads._stage(stage)
    (argv, label), _ = ctx.shell.run.call_args
    guarded = split_guarded(argv)
    scenario, action, _options = STAGES[stage]
    expected = STAGE_OPTIONS[stage]
    namespace = ['unshare', '--mount', '--propagation', 'private'] if expected.get('private_mount') else []
    if expected.get('tools_path'):
        digest = hashlib.sha256((tools / 'SHA256SUMS').read_bytes()).hexdigest()
        interpreter = ['sh', '-c', LAUNCH_GUARD, 'fone-bundle-check', SERVICES_REMOTE, digest, 'env',
                       f'PATH={SERVICES_REMOTE}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin', '/usr/bin/python3']
    else:
        # Health starts only dmesg, from sudo's secure_path.
        interpreter = ['python3']
    assert (label, guarded.sudo) == ('dut-' + stage, True)
    assert guarded.launch == [*namespace, *interpreter, '-B', f'{SERVICES_REMOTE}/scenarios/{scenario}.py', action]


@pytest.mark.parametrize('stage', ROWS)
def test_the_gate_refuses_before_any_program_starts(tmp_path, stage):
    row = STAGE_TABLE[stage]
    stages = StageRoot(tmp_path / 'stage-root')
    boot = stages.dut_root / 'proc/sys/kernel/random/boot_id'
    if row.gate == PASSED_BASELINE:
        code, reply = run(stages, stage)
        assert (code, reply['value']['status'], reply['error']) == (
            1, 'error', 'A successful baseline stage is required')
        assert stages.events() == []
        # A passed baseline of the boot before an unplanned reboot.
        stages.baseline()
        before = stages.events()
        boot.write_text('another-boot\n')
        code, reply = run(stages, stage)
        assert (code, reply['value']['status']) == (1, 'error'), reply
        assert reply['error'] in ('DUT boot_id changed during the stage',
                                  f'Unexpected reboot: expected {BOOT_BEFORE}, found another-boot'), reply
        assert stages.events() == before
    elif row.gate == CREATES_BASELINE:
        stages.baseline()
        saved, before = (stages.results / 'baseline.json').read_bytes(), stages.events()
        code, reply = run(stages, stage)
        assert (code, reply['value']['status'], reply['error']) == (
            1, 'error', 'Baseline already exists; request replace: true after an intentional reboot')
        assert stages.events() == before
        # The passed baseline stays; the refused attempt has its own file.
        assert (stages.results / 'baseline.json').read_bytes() == saved
        assert json.loads((stages.results / 'baseline-attempt.json').read_text())['status'] == 'error'
    else:
        assert row.gate == EXPECTED_BOOT
        request = {**row.request(stages), 'expected_boot_id': 'another-boot'}
        code, reply = run(stages, stage, request)
        assert (code, reply['value']['status'], reply['error']) == (1, 'error',
                                                           f'Expected boot another-boot, found {BOOT_BEFORE}')
        assert stages.events() == []
        # No baseline gate: on the expected boot it runs without any baseline.
        assert not (stages.results / 'baseline.json').exists()
        assert run(stages, stage)[0] == 0


# A load of 0.3 s in front of the frozen fake: the telemetry thread samples while it runs.
SLOW = '''import os, sys, time
time.sleep(0.3)
os.execv({real!r}, [{real!r}, *sys.argv[1:]])
'''


@pytest.mark.parametrize('stage', ROWS)
def test_telemetry_rows_carry_the_stage_label(tmp_path, stage):
    row = STAGE_TABLE[stage]
    stages = start(tmp_path, stage)
    if row.monitor == THREAD:
        real = stages.remote / ('tools/selftests' if row.load == SELFTEST else 'tools/bin') / row.load
        stages.tool(row.load, SLOW.format(real=str(real)))
    code, reply = run(stages, stage, patches=[(watchdog, 'SAMPLE_SECONDS', 0.05)])
    assert code == 0, reply
    samples = sample_sets(stages.results, stage)
    if row.monitor == THREAD:
        # More than the samples at the monitor's start and end: the thread sampled during the load.
        assert len(samples) > 2, samples
        assert reply['value']['telemetry'] == {'samples': len(samples), 'maximum_temperature_mc': THERMAL_ZONE[1],
                                      'error': None}
    elif row.monitor == ONE_SAMPLE:
        assert len(samples) == 1 and 'telemetry' not in reply['value'], (samples, reply)
    else:
        assert row.monitor == NO_MONITOR
        assert samples == [] and 'telemetry' not in reply['value'], (samples, reply)


@pytest.mark.parametrize('stage', ROWS)
def test_a_rerun_moves_the_owned_files_into_history(tmp_path, stage):
    row = STAGE_TABLE[stage]
    stages = start(tmp_path, stage)
    request = row.request(stages)
    before = top(stages.results)
    code, reply = run(stages, stage, request)
    assert code == 0, reply
    first = {name: data for name, data in top(stages.results).items() if name not in before}
    history = stages.results / 'history'
    if row.rotation == OWN_COPIES:
        code, reply = run(stages, stage, {'replace': True})
        assert code == 0, reply
        copies, = history.iterdir()
        assert copies.name.isdigit()
        assert {name: data for name, data in top(copies).items()} == {
            name: data for name, data in first.items() if name in top(copies)}
        assert 'baseline.json' in top(copies) and (stages.results / 'baseline.json').exists()
        return
    assert row.rotation == OWNED
    first = {name: data for name, data in first.items() if not kept(name)}
    assert stage + '.json' in first
    # The second attempt fails before any program: only its stage file is written.
    if row.gate == PASSED_BASELINE:
        watchdog.write_json(stages.results / 'baseline.json', {'stage': 'baseline', 'status': 'fail'})
    else:
        request = {**request, 'expected_boot_id': 'another-boot'}
    code, reply = run(stages, stage, request)
    assert code == 1, reply
    rotated, = history.iterdir()
    assert re.fullmatch(re.escape(stage) + '-[0-9]+', rotated.name), rotated.name
    # Exactly the last attempt's own files, moved: none left beside the new stage file.
    assert top(rotated) == first
    assert not set(first) - {stage + '.json'} & set(top(stages.results))


@pytest.mark.parametrize('stage', ROWS)
def test_a_stop_kills_the_whole_load_group(tmp_path, stage):
    row = STAGE_TABLE[stage]
    stages = start(tmp_path, stage)
    pids = tmp_path / 'pids.txt'
    # The row's first long-running program, as a TERM-ignoring leader with a TERM-ignoring child.
    stages.tool(row.load, stubborn_load(pids))
    request = row.request(stages)
    fired = {}

    def trigger():
        # Bounded, so a load that never records its pids cannot hold the stage forever.
        deadline = time.monotonic() + 30
        while len(recorded(pids)) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        fired.update(both=len(recorded(pids)) >= 2, at=time.monotonic())
        watchdog.stop_requested(int(signal.SIGTERM), None)
        # Watched while the stage still runs its cleanup, so the time is the load's, not the stage's.
        while any(alive(pid) for pid in recorded(pids)) and time.monotonic() < fired['at'] + 10:
            time.sleep(0.02)
        fired['gone'] = time.monotonic()

    thread = threading.Thread(target=trigger, daemon=True)
    try:
        thread.start()
        # run_command starts each command in its own session; the group is the one killed.
        code, reply = run(stages, stage, request)
        returned = time.monotonic()
        thread.join(timeout=60)
        assert fired['both'], recorded(pids)
        assert [pid for pid in recorded(pids) if alive(pid)] == []
        assert fired['gone'] - fired['at'] <= LOAD_GONE_SECONDS, fired
        assert returned - fired['at'] < STAGE_EXIT_SECONDS
        assert (code, reply['value']['status'], reply['error']) == (1, 'interrupted',
                                                           f'Runner interrupted by signal {int(signal.SIGTERM)}')
    finally:
        thread.join(timeout=60)
        reap(recorded(pids))


@pytest.mark.parametrize('outcome', ['pass', 'interrupted'])
@pytest.mark.parametrize('stage', ROWS)
def test_the_stage_file_has_its_name_and_status(tmp_path, stage, outcome):
    row = STAGE_TABLE[stage]
    stages = start(tmp_path, stage)
    # Interrupted by a lost controller at its first command, as when the SSH client dies.
    patches = [(watchdog, 'reader_gone', lambda: True)] if outcome == 'interrupted' else []
    code, reply = run(stages, stage, patches=patches)
    if outcome == 'pass':
        assert (code, reply['value']['status']) == (0, 'pass'), reply
        assert judged(stage, code, reply) is None
    else:
        assert (code, reply['value']['status'], reply['error']) == (
            1, 'interrupted', 'Controller connection lost: the stdout reader is gone')
        assert judged(stage, code, reply) is Failure
    for name, statuses in row.stage_files.items():
        document = json.loads((stages.results / name).read_text())
        assert (document['stage'], document['status']) == (stage, statuses[outcome]), (name, document)


@pytest.mark.parametrize('stage', ROWS)
def test_a_special_status_reaches_the_host_as_its_exception(tmp_path, stage):
    row = STAGE_TABLE[stage]
    stages = start(tmp_path, stage)
    # A request the stage refuses: exit 2, nothing written and nothing started.
    request = {**row.request(stages), 'unknown': 1}
    before, events = top(stages.results), stages.events()
    code, reply = run(stages, stage, request)
    assert (code, reply['value']['status']) == (2, 'refused'), reply
    assert top(stages.results) == before and stages.events() == events
    assert judged(stage, code, reply) is row.special['refused']
    assert str(raised(stage, code, reply)) == f'Workload {stage} failed: ' + reply['error']
    # The removable stage's own reply when no card is visible (the frozen lsblk shows none).
    card = StageRoot(tmp_path / 'no-card')
    card.baseline()
    code, absent = card.run('storage', ['removable'])
    assert (code, absent['value']['status'], absent['error_code']) == (1, 'missing_removable', 'missing_removable')
    assert judged(stage, code, absent) is row.special['missing_removable']
    # The skip carries the stage's own words; a failure names the stage.
    assert str(raised(stage, code, absent)) == (absent['error'] if stage == 'storage-removable'
                                                else f'Workload {stage} failed: ' + absent['error'])
    # Only exit 1 with that reply is the skip; a stage that ended otherwise failed.
    assert judged(stage, 2, absent) is Failure
    # No thermal sensor left after the baseline.
    shutil.rmtree(stages.dut_root / 'sys/class/thermal')
    code, reply = run(stages, stage)
    expected = row.special['missing_dependency']
    assert judged(stage, code, reply) is expected, reply
    if expected is not None:
        assert (code, reply['value']['status']) == (1, 'missing_dependency'), reply
        assert reply['error'] == 'No thermal sensors are available for load monitoring'
    if expected is LoadMonitoringFailed:
        # The monitor's own error decides, whatever status it led to.
        assert reply['error_code'] == 'load_monitoring_failed', reply
        assert str(raised(stage, code, reply)) == 'Workload monitoring failed: ' + reply['error']


# Every status a stage ends with, and the exit code its stage file gives it (refused: 2; pass: 0).
STATUS_EXITS = {'pass': 0, 'error': 1, 'fail': 1, 'interrupted': 1, 'timeout': 1, 'missing_dependency': 1,
                'missing_removable': 1, 'refused': 2}
MONITOR_ERROR = 'DUT boot_id changed during the stage'
# The error_code each failed stage status gives its envelope (result-contract's code table); error and fail none.
STATUS_CODES = {'error': None, 'fail': None, 'interrupted': 'interrupted', 'timeout': 'timeout',
                'missing_dependency': 'missing_dependency', 'missing_removable': 'missing_removable',
                'refused': 'refused'}
LEASE = {'state': 'armed', 'stdout': 'fifo'}


@pytest.mark.parametrize('stage', ROWS)
def test_every_stage_status_keeps_its_host_outcome(stage):
    """D-07 for each row, printed by the device's printer and read by the real parser: one
    typed exception per condition the host acts on, at exit 1 only; everything else exactly
    Failure with the stage's failure message."""
    row = STAGE_TABLE[stage]
    for status, code in STATUS_EXITS.items():
        reply = {'stage': stage, 'status': status, **({} if status == 'pass' else {'error': 'stage said ' + status})}
        envelope = json.loads(printed(reply, LEASE))
        if status != 'pass':
            assert envelope.get('error_code') == STATUS_CODES[status], (status, envelope)
        # The same envelope at the refusal's exit too: only exit 1 maps to a typed exception, and
        # exit 2 goes only with a refusal.
        for exit_code in [0] if status == 'pass' else sorted({code, 2}):
            exc = raised(stage, exit_code, envelope)
            where = (status, exit_code)
            if status == 'pass':
                assert exc is None, where
            elif exit_code == 2 and status != 'refused':
                assert (type(exc), str(exc)) == (Failure, f'dut-{stage}: exit 2 contradicts the reply error_code '
                                                          f'{envelope.get("error_code", "(none)")}'), where
            elif (status, exit_code, stage) == ('missing_removable', 1, 'storage-removable'):
                assert (type(exc), str(exc)) == (RemovableStorageUnavailable, reply['error']), where
            else:
                assert (type(exc), str(exc)) == (Failure, f'Workload {stage} failed: ' + reply['error']), where
            if status == 'pass' or row.monitor != THREAD:
                # Only the telemetry thread reports a monitor error; the other rows have no telemetry key.
                continue
            monitored = {**reply, 'telemetry': {'samples': 1, 'maximum_temperature_mc': None, 'error': MONITOR_ERROR}}
            exc = raised(stage, exit_code, json.loads(printed(monitored, LEASE)))
            # The monitor's code is no refusal: at exit 2 that is a contradiction.
            expected = ((LoadMonitoringFailed, 'Workload monitoring failed: ' + MONITOR_ERROR) if exit_code == 1
                        else (Failure, f'dut-{stage}: exit 2 contradicts the reply error_code load_monitoring_failed'))
            assert (type(exc), str(exc)) == expected, where


@pytest.mark.parametrize('value', [{'status': 'fail'}, {}, None], ids=['fail', 'no status', 'no document'])
def test_a_passed_envelope_of_a_stage_that_did_not_pass_is_a_failure(value):
    # print_reply never passes such a stage; a device bug that did must not read as a pass.
    forged = {'status': 'passed', 'value': value, 'error': None, 'diagnostics': {'lease': LEASE}, 'steps': []}
    exc = raised('cpu', 0, forged)
    status = (value or {}).get('status')
    assert (type(exc), str(exc)) == (Failure, f'Workload cpu failed: the reply passed a stage with status {status!r}')


@pytest.mark.parametrize('outcome', ['pass', 'error'])
@pytest.mark.parametrize('stage', ROWS)
def test_a_stage_reply_marks_the_workspace_shows_its_lease_and_is_attached_once(tmp_path, stage, outcome):
    """D-06 through the real SSH transport: a failed stage also created the workspace and
    shows its lease on the Command step; the attachment leaves out a launch's tool output,
    which the returned value keeps for the host's parsers."""
    tools = tmp_path / 'tools'
    fake_bundle(tools)
    ctx = RunContext(SimpleNamespace(output=tmp_path / 'run', started_at=None, timeout_seconds=300,
                                     tools_dir=str(tools)))
    ctx.remote = SERVICES_REMOTE
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    ctx.reporting = reporting = RecordingReporting(Sanitizer())
    reply = {'stage': stage, 'status': outcome, **({} if outcome == 'pass' else {'error': 'stage said error'})}
    if stage not in STAGES:
        reply.update(steps=[], output={stage + '.log': 'returned tool output'}, truncated=False)
    completed = SimpleNamespace(returncode=0 if outcome == 'pass' else 1, stdout=printed(reply, LEASE))
    assert ctx.remote_created is False
    with patch('fone_testing.infrastructure.transports.commands.subprocess.run', return_value=completed):
        if stage in STAGES:
            call = lambda: ctx.dut.workloads._stage(stage)
        else:
            plan = STAGE_TABLE[stage].request(None)
            call = lambda: ctx.dut.workloads._stage(stage, commands=plan['commands'], budget=plan['budget_seconds'],
                                                    host_verdict=plan['host_verdict'])
        if outcome == 'pass':
            assert call() == {key: item for key, item in reply.items() if key != 'steps'}
        else:
            with pytest.raises(Failure) as caught:
                call()
            assert (type(caught.value), str(caught.value)) == (Failure, f'Workload {stage} failed: stage said error')
    assert ctx.remote_created is True
    step = reporting.recorded.index(json.dumps('Command dut-' + stage))
    title = json.dumps('DUT workload result')
    attached = reporting.recorded.index(title)
    facts = [json.loads(text) for text in reporting.recorded[step + 2:attached] if text.startswith('{"')]
    assert facts == [{'exit_code': completed.returncode}, {'lease': 'armed (fifo)'}]
    # A foreground stage shows its lease as that fact only, never as a step of its own (background stages do).
    assert not [text for text in reporting.recorded if text.startswith(json.dumps('Launcher lease:')[:-1])]
    assert reporting.recorded.count(title) == 1
    document = json.loads(reporting.recorded[attached + 1])
    assert document['diagnostics'] == {'lease': LEASE}
    assert document['value'] == {key: item for key, item in reply.items() if key not in ('steps', 'output')}
    assert not any('returned tool output' in text for text in reporting.recorded)
