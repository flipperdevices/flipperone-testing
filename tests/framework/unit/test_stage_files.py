"""Which files a stage owns in results/, how a repeated stage keeps them, and where root writes.

``_watchdog.STAGE_FILES`` is the one table of stage file names: history rotation and the
launcher's plan rules both read it. Stages run in-process (scenarios/launcher.py loaded the
DUT way with its sibling ``_watchdog``), ``_watchdog.PROC``/``SYS`` pointing at a fake root.
"""
import contextlib
import io
import itertools
import json
import os
import signal
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from fone_testing.domains.storage.operations import STORAGE_REFERENCE
from fone_testing.platforms.linux.scenarios import scenario_reply
from fone_testing.platforms.linux.workloads import command_plan
from tests.framework.fakes import scenario_loader
from tests.framework.unit.test_golden_results import GOLDEN_RESULTS

launcher = scenario_loader.load('launcher')
watchdog = scenario_loader.load('_watchdog')
health = scenario_loader.load('health')
kselftest = scenario_loader.load('kselftest')
storage = scenario_loader.load('storage')

BOOT = 'boot-1'
# A table entry as file names: an indexed family by two of its members.
INDICES = ('0', '17')
# What no stage owns: shared, kept across attempts, or another mechanism's.
RESERVED = ('telemetry.csv', 'history', 'selftest-attempts', STORAGE_REFERENCE)


def names(entry):
    return [entry.replace('<i>', index) for index in INDICES] if '<i>' in entry else [entry]


def owners(name):
    return [stage for stage in watchdog.STAGE_FILES if watchdog.owned(stage, name)]


def never_rotated(name):
    return name.startswith('baseline') or name == 'telemetry.csv' or (
        name.startswith('selftest-') and name.endswith('.log'))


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
        yield SimpleNamespace(results=tmp_path / 'results', tmp=tmp_path)


def passed_baseline(results):
    results.mkdir(exist_ok=True)
    watchdog.write_json(results / 'baseline.json', {'stage': 'baseline', 'status': 'pass', 'boot_id': BOOT})


def launch(results, stage, plan):
    """``launch <stage>`` with ``plan`` (output: ``results``) on stdin; (exit code, reply)."""
    printed = io.StringIO()
    with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps({**plan, 'output': str(results)}))), \
            contextlib.redirect_stdout(printed):
        code = launcher.main(['launch', stage])
    return code, scenario_reply(printed.getvalue().encode(), code, 'dut-stage')


def files(directory):
    return sorted(str(path.relative_to(directory)) for path in directory.rglob('*')) if directory.exists() else []


def test_stage_file_table_owns_each_name_once():
    entries = [entry for table in watchdog.STAGE_FILES.values() for entry in table]
    assert len(entries) == len(set(entries))
    for stage, table in watchdog.STAGE_FILES.items():
        for entry in table:
            for name in names(entry):
                assert owners(name) == [stage], (stage, name)
    # The three storage stages sit side by side: none takes another's files.
    for name in [name for entry in watchdog.STAGE_FILES['storage'] for name in names(entry)]:
        assert not name.startswith(('storage-removable', 'storage-after-reboot')), name
    assert set(launcher.LAUNCH_STAGES) <= set(watchdog.STAGE_FILES)


def test_owned_names_avoid_reserved_names():
    owned = [name for table in watchdog.STAGE_FILES.values() for entry in table for name in names(entry)]
    for name in owned:
        assert name not in RESERVED and not name.startswith('baseline'), name
    for name in [*RESERVED, 'baseline.json', 'baseline-dmesg.log', 'selftest-pidfd-pidfd_open_test.log',
                 'storage-lsblk-.log', 'storage-lsblk-x.log', 'cpu-first.log', 'cpuinfo.log']:
        assert owners(name) == [], name


def test_every_golden_results_file_is_owned_or_never_rotated():
    for path in GOLDEN_RESULTS:
        parts = path.split('/')
        if parts[1] == 'history':
            # history/<stage>-<n>/<name>: rotation put there only the stage's own files.
            stage = parts[2].removesuffix('-<n>')
            assert watchdog.owned(stage, parts[3]), path
        elif len(parts) == 2:
            name = parts[1]
            # Its stage is the longest stage name it starts with; final-check's other names have none.
            stage = max((stage for stage in watchdog.STAGE_FILES if name.startswith(stage)), key=len,
                        default='final-check')
            assert owners(name) == ([] if never_rotated(name) else [stage]), path
        else:
            assert parts[1] == 'selftest-attempts', path
            assert owners(parts[1]) == [], path


@pytest.mark.parametrize('stage, commands, reason', [
    ('cpu', [{'result': 'cpu-one.json'}], 'result'),
    ('cpu', [{'log': 'cpu-first.log'}], 'log'),
    ('cpu', [{'log': 'memory.log'}], 'log'),
    ('memory', [{'log': 'memory-extra.log'}], 'log'),
    ('memory', [{'log': 'memory-stress.json'}], 'log'),
    ('memory', [{'result': 'memory-stress.log'}], 'result'),
    ('memory', [{'result': 'memory.json'}], 'result'),
    ('network-server', [{'log': 'storage.log'}], 'log'),
    # Every command needs its own owned name: the second memory command writes the first one's result.
    ('memory', [{'log': 'memory-stress.log', 'result': 'memory-stress.json'}, {'result': 'memory-stress.json'}],
     'twice'),
    ('cpu', [{}, {}], 'twice'),
], ids=['cpu-free-result', 'cpu-free-log', 'cpu-other-stage-log', 'memory-free-log', 'memory-json-log',
        'memory-log-result', 'memory-stage-file-result', 'network-server-storage-log', 'memory-result-twice',
        'cpu-two-commands'])
def test_launch_plan_names_must_be_owned_by_the_stage(dut, stage, commands, reason):
    passed_baseline(dut.results)
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': [sys.executable, '-c', f'open({str(marker)!r}, "w").close()'],
                          'timeout_seconds': 5, **command} for command in commands])
    code, reply = launch(dut.results, stage, plan)
    assert (code, reply['value']['status']) == (2, 'refused'), reply
    assert reason in reply['error']
    assert not marker.exists()
    assert files(dut.results) == ['baseline.json']


def test_owned_plan_names_are_accepted(dut):
    # The other side of the refusals: memory's own names, as the host's memory plan writes them.
    passed_baseline(dut.results)
    plan = command_plan([{'argv': [sys.executable, '-c', 'pass'], 'timeout_seconds': 5, 'log': 'memory-stress.log',
                          'result': 'memory-stress.json'},
                         {'argv': [sys.executable, '-c', 'pass'], 'timeout_seconds': 5}])
    code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    assert {'memory.json', 'memory.log', 'memory-stress.log', 'memory-stress.json'} <= set(files(dut.results))


def test_a_stage_file_keeps_the_stages_own_start_time(dut):
    # P-03: the merged command result once replaced the stage's started_at with its last command's.
    passed_baseline(dut.results)
    ticks = itertools.count()
    plan = command_plan([{'argv': [sys.executable, '-c', 'pass'], 'timeout_seconds': 5, 'log': 'memory-stress.log',
                          'result': 'memory-stress.json'},
                         {'argv': [sys.executable, '-c', 'pass'], 'timeout_seconds': 5}])
    with mock.patch.object(watchdog, 'timestamp', side_effect=lambda: f'tick-{next(ticks):03d}'):
        code, reply = launch(dut.results, 'memory', plan)
    assert code == 0, reply
    document = json.loads((dut.results / 'memory.json').read_text())
    command = json.loads((dut.results / 'memory-stress.json').read_text())
    # The first timestamp is the stage's; the command record keeps its own, later one.
    assert document['started_at'] == 'tick-000'
    assert document['started_at'] < command['started_at'] < document['finished_at']


@pytest.mark.parametrize('stop', [True, False], ids=['stop-before-publish', 'no-stop'])
def test_a_stop_after_the_last_sample_is_checked_before_publish(dut, stop):
    # 06 NT-04: publish moves a new storage reference over the retained one; a stop that came
    # after the monitor's last sample once let it run, leaving that reference behind an interrupted stage.
    passed_baseline(dut.results)
    publish = mock.Mock()
    exit_monitor = watchdog.Monitor.__exit__

    def last_sample_then_stop(monitor, *details):
        exit_monitor(monitor, *details)
        if stop:
            watchdog.stop_requested(signal.SIGTERM, None)

    printed = io.StringIO()
    try:
        with mock.patch.object(watchdog.Monitor, '__exit__', last_sample_then_stop), \
                contextlib.redirect_stdout(printed):
            code = watchdog.serve([], lambda _argv, lease: watchdog.run_stage(
                'storage', dut.results, lambda _monitor, _directory: {}, lease=lease, monitored=True, rotate=True,
                publish=publish))
    finally:
        watchdog.STOP.clear()
        watchdog.STOP_SIGNALS.clear()
    reply = scenario_reply(printed.getvalue().encode(), code, 'dut-storage')
    document = json.loads((dut.results / 'storage.json').read_text())
    assert document['telemetry']['samples'] == 2
    if stop:
        assert (code, reply['status'], reply['value']['status'], document['status']) == (
            1, 'failed', 'interrupted', 'interrupted'), reply
        assert reply['error_code'] == 'interrupted'
        assert document['error'].startswith('Runner interrupted by signal ')
        assert not publish.called
    else:
        assert (code, reply['status'], reply['value']['status'], document['status']) == (
            0, 'passed', 'pass', 'pass'), reply
        assert publish.call_count == 1


def run_cpu(results, text):
    plan = command_plan([{'argv': [sys.executable, '-c', f'print({text!r})'], 'timeout_seconds': 5}])
    return launch(results, 'cpu', plan)


def test_repeated_stage_moves_its_owned_files_into_history(dut):
    passed_baseline(dut.results)
    assert run_cpu(dut.results, 'first run')[0] == 0
    # Another stage's file and a shared one are not the cpu stage's to move.
    (dut.results / 'memory.log').write_text('memory\n')
    # The second attempt fails at the baseline gate, before its command could write cpu.log.
    watchdog.write_json(dut.results / 'baseline.json', {'stage': 'baseline', 'status': 'fail'})
    code, reply = run_cpu(dut.results, 'second run')
    assert (code, reply['value']['status']) == (1, 'error'), reply
    assert 'baseline' in reply['error']
    rotated, = (dut.results / 'history').iterdir()
    assert rotated.name.startswith('cpu-') and rotated.name[len('cpu-'):].isdigit()
    assert sorted(path.name for path in rotated.iterdir()) == ['cpu.json', 'cpu.log']
    assert (rotated / 'cpu.log').read_text().strip() == 'first run'
    assert json.loads((rotated / 'cpu.json').read_text())['status'] == 'pass'
    # No stale top-level log beside the failed attempt's stage file.
    assert not (dut.results / 'cpu.log').exists()
    assert json.loads((dut.results / 'cpu.json').read_text())['status'] == 'error'
    assert {'memory.log', 'telemetry.csv', 'baseline.json'} <= set(files(dut.results))


def test_a_rotation_error_is_an_error_reply(dut):
    passed_baseline(dut.results)
    assert run_cpu(dut.results, 'first run')[0] == 0
    # A file where the history directory belongs: the rotation cannot create it.
    (dut.results / 'history').write_text('not a directory\n')
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': [sys.executable, '-c', f'open({str(marker)!r}, "w").close()'],
                          'timeout_seconds': 5}])
    code, reply = launch(dut.results, 'cpu', plan)
    assert (code, reply['value']['status']) == (1, 'error'), reply
    assert reply['error'].startswith('FileExistsError: ')
    assert not marker.exists()
    document = json.loads((dut.results / 'cpu.json').read_text())
    assert (document['status'], document['error']) == ('error', reply['error'])


def listing(root):
    return sorted((path.relative_to(root).as_posix(), path.read_bytes() if path.is_file() else None)
                  for path in root.rglob('*'))


def started(module, argv, request):
    """``module.main(argv)`` with ``request`` on stdin; (exit code, reply)."""
    printed = io.StringIO()
    with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(request))), contextlib.redirect_stdout(printed):
        code = module.main(argv)
    return code, scenario_reply(printed.getvalue().encode(), code, 'dut-stage')


# One writing stage of each scenario file, by its request without the output.
WRITERS = {
    'launcher': (launcher, ['launch', 'cpu'], command_plan([{'argv': [sys.executable, '-c', 'pass'],
                                                             'timeout_seconds': 5}])),
    'health': (health, ['final-check'], {}),
    'storage': (storage, ['ufs'], {'size_mib': 1}),
    'kselftest': (kselftest, ['run'], {'selftest_dir': '/nonexistent/selftests', 'test': kselftest.SELFTESTS[0]}),
}


@pytest.mark.parametrize('writer', list(WRITERS))
def test_a_symlinked_results_directory_is_refused_and_its_target_untouched(dut, writer):
    # The link target holds a passed baseline, so a stage that followed the link would run there.
    target = dut.tmp / 'elsewhere'
    passed_baseline(target)
    (dut.tmp / 'results').symlink_to(target, target_is_directory=True)
    before, outside = listing(target), listing(dut.tmp / 'dut')
    module, argv, request = WRITERS[writer]
    with mock.patch.object(watchdog, 'run_command') as invoked:
        code, reply = started(module, argv, {**request, 'output': str(dut.results)})
    assert (code, reply['value']['status']) == (1, 'error'), reply
    assert reply['error'] == f'Output directory is not a directory (a symbolic link is refused): {dut.results}'
    assert not invoked.called
    assert listing(target) == before and listing(dut.tmp / 'dut') == outside
    assert (dut.tmp / 'results').is_symlink()


@pytest.mark.parametrize('where', ['workspace', 'other-name'])
@pytest.mark.parametrize('writer', list(WRITERS))
def test_an_output_not_named_results_is_refused_before_anything_is_written(dut, writer, where):
    # The workspace holds a passed baseline, so a stage that accepted it would run and write there.
    passed_baseline(dut.tmp)
    output = dut.tmp if where == 'workspace' else dut.tmp / 'evidence'
    before = listing(dut.tmp)
    module, argv, request = WRITERS[writer]
    with mock.patch.object(watchdog, 'run_command') as invoked:
        code, reply = started(module, argv, {**request, 'output': str(output)})
    assert (code, reply['value']['status'], reply['error']) == (2, 'refused',
                                                       'Request output must be a directory named results'), reply
    assert not invoked.called and listing(dut.tmp) == before


@pytest.mark.parametrize('output', ['/', '/etc', '/var/tmp/fone-nightly'])
def test_only_a_directory_named_results_is_an_output(output):
    with pytest.raises(watchdog.Refused, match='^Request output must be a directory named results$'):
        watchdog.output_path({'output': output})
    results = output.rstrip('/') + '/results'
    assert str(watchdog.output_path({'output': results})) == results


@pytest.mark.parametrize('kind', ['world-writable', 'symlink', 'missing', 'foreign-owner'])
def test_an_unsafe_workspace_is_refused(dut, kind):
    workspace = dut.tmp / 'workspace'
    real = dut.tmp / 'real-workspace'
    real.mkdir()
    uid = os.getuid()
    if kind == 'world-writable':
        workspace.mkdir()
        workspace.chmod(0o777)
    elif kind == 'symlink':
        workspace.symlink_to(real, target_is_directory=True)
    elif kind == 'foreign-owner':
        # This user's directory, seen by a stage run for another user (neither root nor SUDO_UID).
        workspace.mkdir()
        uid = os.getuid() + 1
    before = listing(dut.tmp)
    marker = dut.tmp / 'started'
    plan = command_plan([{'argv': [sys.executable, '-c', f'open({str(marker)!r}, "w").close()'],
                          'timeout_seconds': 5}])
    with mock.patch.object(watchdog.os, 'getuid', return_value=uid), mock.patch.dict(os.environ):
        os.environ.pop('SUDO_UID', None)
        code, reply = launch(workspace / 'results', 'cpu', plan)
    assert (code, reply['value']['status']) == (1, 'error'), reply
    assert reply['error'].startswith('Output workspace ') and str(workspace) in reply['error']
    assert not marker.exists()
    assert listing(dut.tmp) == before


def test_results_is_created_without_parents(dut, monkeypatch):
    monkeypatch.delenv('SUDO_UID', raising=False)
    umask = os.umask(0o022)
    os.umask(umask)
    # Absent under a good workspace: created by this stage, at most rwxr-xr-x.
    code, reply = run_cpu(dut.results, 'run')
    assert (code, reply['value']['status']) == (1, 'error') and 'baseline' in reply['error'], reply
    assert dut.results.is_dir() and not dut.results.is_symlink()
    assert dut.results.stat().st_mode & 0o777 == 0o755 & ~umask
    assert files(dut.results) == ['cpu.json']
    # An existing real directory of this user is accepted as it is; a group-writable workspace too.
    dut.tmp.chmod(0o770)
    watchdog.prepare_output(dut.results)
    assert files(dut.results) == ['cpu.json']
    # Another user's directory is accepted for the user sudo ran the stage for.
    monkeypatch.setenv('SUDO_UID', str(os.getuid()))
    with mock.patch.object(watchdog.os, 'getuid', return_value=0):
        watchdog.prepare_output(dut.results)
    monkeypatch.delenv('SUDO_UID')
    with mock.patch.object(watchdog.os, 'getuid', return_value=0), \
            pytest.raises(watchdog.StageFailure, match='belongs to uid'):
        watchdog.prepare_output(dut.results)
    # A world-writable results/ is refused, and nothing is created below a missing workspace.
    dut.results.chmod(0o777)
    with pytest.raises(watchdog.StageFailure, match='writable by others'):
        watchdog.prepare_output(dut.results)
    with pytest.raises(watchdog.StageFailure, match='does not exist'):
        watchdog.prepare_output(dut.tmp / 'missing' / 'results')
    assert not (dut.tmp / 'missing').exists()
