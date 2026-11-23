"""PIN-01 and PIN-06 (P-10): the report contract of today's Nightly evidence.

Research pin tests P-01 and P-10. Every assertion reads evidence written by today's
device stage code through the real host path and archived by the real
``Suite.collect`` (tests/framework/fakes/device_stages.py); only fields the report or
the host reads are asserted. These pins are frozen for the milestone: a later phase
that has to edit one is changing the report contract.
"""
import csv
from datetime import datetime
import io
import json
import math
from pathlib import Path
import re

import pytest

from fone_testing.reporting.allure.metric_definitions import METRICS
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from tests.framework.fakes.device_stages import run_golden_nightly, stage_outcome

# measurements.py reads cpu.bogo_ops_per_second with this expression.
CPU_METRIC = r'stress-ng: metrc:.*?\bcpu\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)'
FINAL_CHECK_FILES = {'final-check.json', 'final-dmesg.log', 'new-dmesg.log', 'kernel-events.json',
                     'network-counters-final.json'}


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    return run_golden_nightly(tmp_path_factory.mktemp('golden'))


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
    hogs = 'stress-ng: info:  [1] dispatching hogs: 8 cpu'
    metrc = 'stress-ng: metrc: [1] cpu 1000 120.00 200.00 0.10 990.93 500.00'
    assert hogs in events[0]['stdout'] and hogs not in events[0]['stderr']
    assert metrc in events[0]['stderr'] and metrc not in events[0]['stdout']
    text = golden.text('results/cpu.log')
    assert hogs in text and metrc in text
    assert re.search(CPU_METRIC, text)[5] == '990.93'


def test_telemetry_header_and_stage_labels(golden):
    text = golden.text('results/telemetry.csv')
    assert text.splitlines()[0] == 'timestamp_utc,stage,kind,sensor,value,unit'
    rows = list(csv.DictReader(io.StringIO(text)))
    assert {row['stage'] for row in rows} == {
        'baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'network-server', 'selftests', 'final-check'}
    temperatures = [row for row in rows if row['stage'] == 'cpu' and row['kind'] == 'temperature']
    assert temperatures
    for row in temperatures:
        assert row['unit'] == 'mC'
        assert datetime.fromisoformat(row['timestamp_utc']).tzinfo is not None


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
    assert number(first['network_counters']['delta']['end0']['rx_dropped'])


def test_ethernet_transfer_writes_both_host_iperf_documents(golden):
    for direction in ('forward', 'reverse'):
        path = golden.output / f'iperf-{direction}.json'
        assert path.is_file(), path
        data = json.loads(path.read_text())
        assert number(data['start']['test_start']['duration'])
        assert number(data['end']['sum_received']['bits_per_second'])
        assert number(data['end']['sum_sent']['retransmits'])


MISSING_REMOVABLE = {'status': 'missing_removable', 'error': 'No SD card is visible to the DUT'}


@pytest.mark.parametrize(('stage', 'returncode', 'reply', 'expected'), [
    ('cpu', 1, {'status': 'error', 'error': 'Thermal limit reached',
                'telemetry': {'error': 'Thermal limit reached'}}, LoadMonitoringFailed),
    ('storage-removable', 1, MISSING_REMOVABLE, RemovableStorageUnavailable),
    ('storage', 1, MISSING_REMOVABLE, Failure),
    ('storage-removable', 2, MISSING_REMOVABLE, Failure),
    ('selftests', 0, {'status': 'incomplete'}, Failure),
    ('memory', 0, {'status': 'pass'}, None),
], ids=['monitoring-error', 'absent-sd', 'missing-removable-on-ufs', 'absent-sd-other-exit',
        'incomplete', 'pass'])
def test_only_monitoring_errors_and_absent_sd_have_special_exceptions(stage, returncode, reply, expected):
    if expected is None:
        assert stage_outcome(stage, returncode, reply) == reply
        return
    with pytest.raises(Failure) as caught:
        stage_outcome(stage, returncode, reply)
    assert type(caught.value) is expected


def test_collect_exclude_path_equals_the_retained_reference_path(golden):
    # The path comes from the device reply, so this survives the constant moving.
    relative = Path(golden.reference['path']).relative_to(golden.remote)
    assert '--exclude=./' + relative.as_posix() in golden.tar_command
    assert golden.rm_command[-1] == str(golden.remote / relative)
    assert './' + relative.as_posix() not in {member.name for member in golden.members()}
    assert not (golden.remote / relative).exists()
