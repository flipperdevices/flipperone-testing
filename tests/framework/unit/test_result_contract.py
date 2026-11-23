"""PIN-01 and PIN-06 (P-10): the report contract of today's Nightly evidence.

Research pin tests P-01 and P-10. Every assertion reads evidence written by today's
device stage code through the real host path and archived by the real
``Suite.collect`` (tests/framework/fakes/device_stages.py); only fields the report or
the host reads are asserted. These pins are frozen for the milestone: a later phase
that has to edit one is changing the report contract.
"""
from collections import Counter
import csv
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shlex

import pytest

from fone_testing.reporting.allure.metric_definitions import METRICS
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from tests.framework.fakes import frozen
from tests.framework.fakes.device_stages import run_golden_nightly, stage_outcome
from tests.framework.fakes.frozen import guard, nightly, stage_tools, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.nightly import (ABSENT_SD_SEQUENCE, FAILED_BASELINE_SEQUENCE,
                                                  MONITOR_FAILURE_SEQUENCE, NIGHTLY_SEQUENCE)
from tests.framework.fakes.frozen.stage_tools import unfrozen_fakes

FROZEN = Path(frozen.__file__).parent

# measurements.py reads cpu.bogo_ops_per_second with this expression.
CPU_METRIC = r'stress-ng: metrc:.*?\bcpu\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)'
# INV-09: telemetry.csv keeps rows under these stage labels.
INV09_STAGES = {'cpu', 'memory', 'network-server', 'storage', 'selftests'}
FINAL_CHECK_FILES = {'final-check.json', 'final-dmesg.log', 'new-dmesg.log', 'kernel-events.json',
                     'network-counters-final.json'}


# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'nightly.py': '255cb45c76c545579d8a24e7adcc2e7b5e87a22e8519b2af44287886152c95e0',
    'stage_tools.py': 'a41641f73eccd7e0728be1fba24fef27a97a77c327041743cdd307b8cd370766',
    'sudo_shim.py': '6164b4192acbcbd7448ad97f3ec5632d17a7c69fa3bbb5ab9b3c533ebb4817bb',
}
FROZEN_MODULES = (frozen, guard, nightly, stage_tools, sudo_shim)


def check_frozen_contract():
    """Every frozen file is unchanged and still holds what it defines (no adapter rebound a name)."""
    digests = {name: hashlib.sha256((FROZEN / name).read_bytes()).hexdigest() for name in FROZEN_DIGESTS}
    assert digests == FROZEN_DIGESTS
    rebound = {module.__name__: rebound_names(module) for module in FROZEN_MODULES}
    assert {name: names for name, names in rebound.items() if names} == {}


@pytest.fixture(scope='module', autouse=True)
def frozen_contract():
    check_frozen_contract()
    yield
    check_frozen_contract()


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    run = run_golden_nightly(tmp_path_factory.mktemp('golden'), NIGHTLY_SEQUENCE)
    # The fakes on disk and the tools that ran are exactly the frozen sources (MR-02).
    assert unfrozen_fakes(run.root) == []
    return run


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def has_pair(argv, name, value):
    return any(argv[index:index + 2] == [name, value] for index in range(len(argv) - 1))


def test_metric_keys_are_the_twelve_reported_keys():
    assert tuple(METRICS) == (
        'cpu.bogo_ops_per_second', 'cpu.peak_temperature_c', 'memory.duration_seconds',
        'ufs.write_mib_s', 'ufs.read_mib_s', 'ethernet.forward_mbit_s', 'ethernet.reverse_mbit_s',
        'diagnostics.i2c_recoveries', 'diagnostics.battery_errors', 'diagnostics.rx_drops',
        'diagnostics.tcp_retransmits_forward', 'diagnostics.tcp_retransmits_reverse')


def test_cpu_document_records_the_tool_argv(golden):
    argv = golden.documents()['results/cpu.json']['argv']
    assert isinstance(argv, list)
    assert argv[0] == 'stress-ng'
    assert has_pair(argv, '--cpu', '0')
    assert has_pair(argv, '--cpu-method', 'all')
    assert has_pair(argv, '--timeout', '120s')
    assert '--verify' in argv
    # Without either stress-ng prints no metrc: line and cpu.bogo_ops_per_second is missing.
    assert '--metrics-brief' in argv or '--metrics' in argv


def test_memory_document_records_memtester_argv_and_the_whole_stage_duration(golden):
    documents = golden.documents()
    memory = documents['results/memory.json']
    assert memory['argv'] == ['memtester', '16M', '1']
    # The vm stress alone sleeps 0.3 s: the last command's own duration would fail this.
    assert number(memory['duration_seconds'])
    assert memory['duration_seconds'] >= documents['results/memory-stress.json']['duration_seconds']


def test_storage_documents_carry_the_fields_the_report_reads(golden):
    documents = golden.documents()
    storage = documents['results/storage.json']
    assert '--size=134217728' in storage['command']['argv']
    assert '--verify=crc32c' in storage['command']['argv']
    assert number(storage['verification']['job']['write']['bw_bytes'])
    assert number(storage['verification']['job']['read']['bw_bytes'])
    assert documents['results/storage-fio.json']['jobs'][0]
    for field in ('boot_id', 'sha256', 'size_mib', 'filesystem_uuid', 'filesystem_root', 'inode'):
        assert field in golden.reference, field


def test_cpu_log_merges_tool_streams_and_matches_the_report_expression(golden):
    events = [event for event in golden.tool_events()
              if event['tool'] == 'stress-ng' and '--cpu' in event['argv']]
    assert len(events) == 1
    metrc = 'stress-ng: metrc: [1] cpu 1000 120.00 200.00 0.10 990.93 500.00'
    marker = 'stress-ng: golden: stderr marker'
    # INV-08: the tool's stdout (where stress-ng prints metrc, bench B9) and its stderr both
    # reach the one cpu.log the report reads.
    assert metrc in events[0]['stdout'] and metrc not in events[0]['stderr']
    assert marker in events[0]['stderr'] and marker not in events[0]['stdout']
    text = golden.text('results/cpu.log')
    assert metrc in text and marker in text
    assert re.search(CPU_METRIC, text)[5] == '990.93'


def test_telemetry_header_and_stage_labels(golden):
    text = golden.text('results/telemetry.csv')
    assert text.splitlines()[0] == 'timestamp_utc,stage,kind,sensor,value,unit'
    rows = list(csv.DictReader(io.StringIO(text)))
    stages = {row['stage'] for row in rows}
    # INV-09 names the labels that must exist; a stage may gain a monitor later, but every
    # label still names a stage the runner ran.
    assert INV09_STAGES <= stages, stages
    assert stages <= set(golden.stage_sequence), stages
    temperatures = [row for row in rows if row['stage'] == 'cpu' and row['kind'] == 'temperature']
    assert temperatures
    for row in temperatures:
        assert row['unit'] == 'mC'
        assert datetime.fromisoformat(row['timestamp_utc']).tzinfo is not None


def test_every_load_starts_after_its_first_telemetry_sample(golden):
    # TOOL-03: the monitor takes its first sample (the boot-id and sensor gate) before the load starts.
    rows = list(csv.DictReader(io.StringIO(golden.text('results/telemetry.csv'))))
    events = golden.tool_events()
    for stage, flag in (('cpu', '--cpu'), ('memory', '--vm')):
        first = min(datetime.fromisoformat(row['timestamp_utc']) for row in rows if row['stage'] == stage)
        started, = [datetime.fromisoformat(event['started_at']) for event in events
                    if event['tool'] == 'stress-ng' and flag in event['argv']]
        assert first <= started, (stage, first, started)


def test_collect_archives_only_results_and_excludes_tools_and_the_reference(golden):
    assert '--exclude=tools' in golden.tar_command
    assert '--exclude=./results/.storage-reference.bin' in golden.tar_command
    members = golden.members()
    for member in members:
        assert member.name in ('.', './', './results') or member.name.startswith('./results/'), member.name
    assert len(members) < 512


def test_final_check_fields_and_rotation_of_its_five_files(golden):
    documents = golden.documents()
    assert documents['results/final-check.json']['dmesg_scope'] == 'whole_expected_boot'
    rotated = {}
    for member in golden.members():
        match = re.fullmatch(r'\./results/history/(final-check-[0-9]+)/([^/]+)', member.name)
        if match and member.isfile():
            rotated.setdefault(match[1], set()).add(match[2])
    assert len(rotated) == 1
    (directory, files), = rotated.items()
    assert files == FINAL_CHECK_FILES
    first = documents[f'results/history/{directory}/final-check.json']
    assert first['dmesg_scope'] == 'since_baseline'
    # The frozen sequence drops 3 packets on end0 during the load (frozen/nightly.py).
    assert first['network_counters']['delta']['end0']['rx_dropped'] == 3


def test_ethernet_transfer_writes_both_host_iperf_documents(golden):
    for direction in ('forward', 'reverse'):
        path = golden.output / f'iperf-{direction}.json'
        assert path.is_file(), path
        data = json.loads(path.read_text())
        assert number(data['start']['test_start']['duration'])
        assert number(data['end']['sum_received']['bits_per_second'])
        assert number(data['end']['sum_sent']['retransmits'])


# MR-C: the argv of every workload tool the golden Nightly runs, tools in stage order, as the
# fake tools received it (whatever wraps them), and the host iperf3 client argv as the real
# Commands.run logged it. The profile id claims these workloads (WORKLOAD_PARAMETERS), and
# TOOL-01..03 move their construction to the host: this is the contract that move keeps.
# Paths and the DUT address are normalised. Flags compare as (option, value) pairs in any order
# (``parsed``), positional arguments in order, and the iperf3 server may carry extra flags. The
# probes the runner itself uses (dmesg, findmnt, lsblk, sha256sum) are not workload parameters
# and are not pinned here.
GOLDEN_TOOL_ARGV = (
    ('stress-ng', ['--cpu', '0', '--cpu-method', 'all', '--verify', '--timeout', '120s', '--metrics-brief']),
    ('stress-ng', ['--vm', '2', '--vm-bytes', '512M', '--vm-keep', '--vm-method', 'all', '--verify', '--abort',
                   '--timeout', '45s', '--metrics-brief']),
    ('memtester', ['16M', '1']),
    ('fio', ['--name=nightly-verify', '--filename=data.bin', '--size=134217728', '--rw=write', '--bs=1M',
             '--ioengine=psync', '--direct=1', '--iodepth=1', '--numjobs=1', '--verify=crc32c', '--do_verify=1',
             '--verify_fatal=1', '--verify_dump=0', '--end_fsync=1', '--output-format=json',
             '--output=<remote>/results/storage-fio.json']),
    ('fio', ['--name=nightly-verify', '--filename=data.bin', '--size=1048576', '--rw=write', '--bs=1M',
             '--ioengine=psync', '--direct=0', '--iodepth=1', '--numjobs=1', '--verify=crc32c', '--do_verify=1',
             '--verify_fatal=1', '--verify_dump=0', '--end_fsync=1', '--output-format=json',
             '--output=<remote>/results/storage-removable-fio.json']),
    ('iperf3', ['--server', '--one-off', '--bind', '<dut>', '--port', '5207', '--json']),
    ('iperf3', ['--server', '--one-off', '--bind', '<dut>', '--port', '5207', '--json']),
    ('pidfd_open_test', []),
    ('membarrier_test_single_thread', []),
    ('membarrier_test_multi_thread', []),
    ('basic_test', []),
)
GOLDEN_HOST_IPERF_ARGV = {
    'forward': ['iperf3', '-c', '<dut>', '-p', '5207', '-t', '60', '-J', '--connect-timeout', '10000', '-P', '2'],
    'reverse': ['iperf3', '-c', '<dut>', '-p', '5207', '-t', '60', '-J', '--connect-timeout', '10000', '-P', '2',
                '-R'],
}
RUNNER_PROBES = ('dmesg', 'findmnt', 'lsblk', 'sha256sum')


def normalised(golden, text):
    for real, name in ((str(golden.remote), '<remote>'), (golden.removable_mount, '<sd>'),
                       (str(golden.root), '<root>'), (golden.suite.network['address'], '<dut>')):
        text = text.replace(real, name)
    return text


def parsed(argv):
    """``(positional arguments in order, Counter of (option, value))`` of an argv.

    ``--name=value`` and ``--name value`` are the same pair; an option followed by another
    option (or by nothing) has the value None. Flag order is therefore not compared, but no
    flag may be added, dropped or given another value.
    """
    positional, options, index = [], Counter(), 0
    while index < len(argv):
        token = argv[index]
        if token.startswith('-') and len(token) > 1:
            name, equals, value = token.partition('=')
            if not equals:
                following = argv[index + 1] if index + 1 < len(argv) else None
                if following is not None and not following.startswith('-'):
                    value, index = following, index + 1
                else:
                    value = None
            options[(name, value)] += 1
        else:
            positional.append(token)
        index += 1
    return positional, options


def test_every_workload_tool_ran_with_the_pinned_argv(golden):
    ran = [(event['tool'], [normalised(golden, value) for value in event['argv']])
           for event in golden.tool_events() if event['tool'] not in RUNNER_PROBES and not event.get('version')]
    # The tools in stage order.
    assert [tool for tool, _ in ran] == [tool for tool, _ in GOLDEN_TOOL_ARGV], ran
    for (tool, argv), (_, expected) in zip(ran, GOLDEN_TOOL_ARGV):
        (positional, options), (pinned_positional, pinned_options) = parsed(argv), parsed(expected)
        assert positional == pinned_positional, (tool, argv)
        if tool == 'iperf3':
            # The server must keep today's flags; an extra bound (bench B10: --idle-timeout) is admissible.
            assert not pinned_options - options, (tool, argv)
        else:
            # The claimed workload: the same flags and values, in any order.
            assert options == pinned_options, (tool, argv)


def test_host_iperf_client_ran_with_the_pinned_argv(golden):
    for direction, expected in GOLDEN_HOST_IPERF_ARGV.items():
        first = (golden.output / f'iperf-{direction}.log').read_text().splitlines()[0]
        assert first.startswith('COMMAND '), first
        argv = [normalised(golden, value) for value in shlex.split(first.removeprefix('COMMAND '))]
        assert parsed(argv) == parsed(expected), argv


# INV-16: the two conditions the host treats specially, produced by today's device code and
# carried to the host through the real host path: no SD card visible to the removable stage's
# own discovery, and the load monitor failing (the boot id changes under the cpu stage).
# The stage's own load tool never ran: the condition is found before the load (TOOL-03 gate).
@pytest.mark.parametrize(('sequence', 'expected', 'load'), [
    (ABSENT_SD_SEQUENCE, RemovableStorageUnavailable, 'fio'),
    (MONITOR_FAILURE_SEQUENCE, LoadMonitoringFailed, 'stress-ng'),
], ids=['absent-sd', 'monitoring-error'])
def test_device_conditions_reach_the_host_as_their_special_exceptions(tmp_path, sequence, expected, load):
    with pytest.raises(Failure) as caught:
        run_golden_nightly(tmp_path / 'golden', sequence)
    assert type(caught.value) is expected, caught.value
    assert load not in tools_run(tmp_path / 'golden')


def test_no_load_runs_after_a_failed_baseline(tmp_path):
    # TOOL-03: a baseline that did not pass stops every load stage, whatever else it records.
    with pytest.raises(Failure) as caught:
        run_golden_nightly(tmp_path / 'golden', FAILED_BASELINE_SEQUENCE)
    assert type(caught.value) is Failure, caught.value
    assert 'stress-ng' not in tools_run(tmp_path / 'golden')


def tools_run(root):
    """Names of the fake tools that ran under the golden ``root`` (frozen tool-events.jsonl)."""
    events = Path(root) / 'tool-events.jsonl'
    return [json.loads(line)['tool'] for line in events.read_text().splitlines()] if events.exists() else []


# Every other failure is a plain Failure. These replies are written by the adapter: the
# point is the host's mapping, and how a reply travels (exit code, reply line, envelope)
# is the adapter's.
@pytest.mark.parametrize(('stage', 'condition'), [
    ('storage', 'absent-sd'),
    ('storage-removable', 'absent-sd-with-runner-error'),
    ('selftests', 'incomplete'),
], ids=['absent-sd-on-ufs', 'absent-sd-with-runner-error', 'incomplete'])
def test_any_other_stage_failure_is_a_plain_failure(stage, condition):
    with pytest.raises(Failure) as caught:
        stage_outcome(stage, condition)
    assert type(caught.value) is Failure


def test_a_passing_stage_returns_its_stage_document():
    document = {'stage': 'memory', 'status': 'pass', 'duration_seconds': 52.3}
    returned = stage_outcome('memory', 'pass', dict(document))
    # Every field of the stage document reaches the caller; the host may add its own.
    assert {key: returned.get(key) for key in document} == document


def test_collect_exclude_path_equals_the_retained_reference_path(golden):
    # PIN-10: the exclude and the removal use the path the device reply names. The file name
    # itself is pinned too (INV-12, the literal exclude in the collect test above), so moving
    # the constant fails that test by intent.
    relative = Path(golden.reference['path']).relative_to(golden.remote)
    assert '--exclude=./' + relative.as_posix() in golden.tar_command
    assert golden.rm_command[-1] == str(golden.remote / relative)
    assert './' + relative.as_posix() not in {member.name for member in golden.members()}
    assert not (golden.remote / relative).exists()


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()
