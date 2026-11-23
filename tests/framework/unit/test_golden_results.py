"""PIN-03: the golden results listing and all twelve metrics of today's Nightly evidence.

Research pin tests P-03 and P-04. Today's device stage code runs every Nightly workload
stage through the real host path (domain call, ``Workloads._stage``, ``Commands.run``)
with fake tools (tests/framework/fakes/device_stages.py); the real ``Suite.collect``
archives ``results/`` and the report reads that archive. These pins are frozen for the
milestone: a later phase that has to edit one is changing the report contract.
"""
import hashlib
from pathlib import Path
import re

import pytest

from fone_testing.reporting.allure.metric_definitions import METRICS
from fone_testing.reporting.allure.workload_metrics import collect_measurements
from tests.framework.fakes.device_stages import run_golden_nightly

FAKES = Path(__file__).resolve().parents[1] / 'fakes'

# Every file of the collected archive, history digits normalised; generated once from
# today's code and pasted verbatim. Never edited to make a later phase pass.
GOLDEN_RESULTS = (
    'results/baseline-cmdline.log',
    'results/baseline-cpuinfo.log',
    'results/baseline-dmesg.log',
    'results/baseline-kernel-events.json',
    'results/baseline-meminfo.log',
    'results/baseline-mounts.log',
    'results/baseline-sysinfo.json',
    'results/baseline-uptime.log',
    'results/baseline.json',
    'results/cpu.json',
    'results/cpu.log',
    'results/final-check.json',
    'results/final-dmesg.log',
    'results/history/final-check-<n>/final-check.json',
    'results/history/final-check-<n>/final-dmesg.log',
    'results/history/final-check-<n>/kernel-events.json',
    'results/history/final-check-<n>/network-counters-final.json',
    'results/history/final-check-<n>/new-dmesg.log',
    'results/history/network-server-<n>/network-server.json',
    'results/history/network-server-<n>/network-server.log',
    'results/history/selftests-<n>/selftests.json',
    'results/history/selftests-<n>/selftests.json',
    'results/history/selftests-<n>/selftests.json',
    'results/kernel-events.json',
    'results/memory-stress.json',
    'results/memory-stress.log',
    'results/memory.json',
    'results/memory.log',
    'results/network-counters-final.json',
    'results/network-server.json',
    'results/network-server.log',
    'results/new-dmesg.log',
    'results/selftest-attempts/membarrier-membarrier_test_multi_thread.json',
    'results/selftest-attempts/membarrier-membarrier_test_single_thread.json',
    'results/selftest-attempts/pidfd-pidfd_open_test.json',
    'results/selftest-attempts/rseq-basic_test.json',
    'results/selftest-membarrier-membarrier_test_multi_thread.log',
    'results/selftest-membarrier-membarrier_test_single_thread.log',
    'results/selftest-pidfd-pidfd_open_test.log',
    'results/selftest-rseq-basic_test.log',
    'results/selftests.json',
    'results/storage-after-reboot-checksum.json',
    'results/storage-after-reboot-findmnt.log',
    'results/storage-after-reboot-sha256.log',
    'results/storage-after-reboot.json',
    'results/storage-findmnt.log',
    'results/storage-fio.json',
    'results/storage-lsblk-0.log',
    'results/storage-removable-findmnt.log',
    'results/storage-removable-fio.json',
    'results/storage-removable-lsblk-0.log',
    'results/storage-removable.json',
    'results/storage-removable.log',
    'results/storage-sha256.log',
    'results/storage.json',
    'results/storage.log',
    'results/telemetry.csv',
)

# sha256 of every frozen-contract segment of the fakes this module depends on.
FROZEN_FAKE_DIGESTS = {
    'local_dut.py:sudo-shim': '307ae133f70dcb474ff7243ca3e63ded42134ea98d46266670ee60a6f250b395',
    'device_stages.py:fake-tools': '4c15b08d3cd7dbb5227564690087248529921a850c202a9457b2014244986b5d',
    'device_stages.py:host-iperf': '4846f725fdd47e6cc5ffc4f2b579b925551e3df163c682470140c26dbc255fea',
    'device_stages.py:nightly-sequence': '43e777efd61824d471c69c05c64eff46bac9d2ecf39a798891c3a2aea14973f2',
    'device_stages.py:stage-outcome': '1be9ec924822181fb7d8de4d75ee515bb282b34279e85637fdba376da0954c32',
}

STAGE_DOCUMENTS = ('baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'network-server',
                   'selftests', 'final-check', 'storage-after-reboot')
MARKER = re.compile(r'# frozen-contract: (begin|end) ([a-z0-9-]+)')


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    return run_golden_nightly(tmp_path_factory.mktemp('golden'))


def frozen_segments(path):
    """``{'<file>:<name>': text}`` of every segment between its begin and end markers."""
    segments, name, lines = {}, None, []
    for line in path.read_text(encoding='utf-8').splitlines(keepends=True):
        match = MARKER.fullmatch(line.rstrip('\n'))
        if match is None:
            if name is not None:
                lines.append(line)
            continue
        kind, marker = match.groups()
        key = path.name + ':' + marker
        if kind == 'begin':
            assert name is None and key not in segments, f'unbalanced or repeated frozen segment {key}'
            name, lines = key, []
        else:
            assert name == key, f'frozen segment end {key} does not close {name}'
            segments[key], name = ''.join(lines), None
    assert name is None, f'frozen segment {name} is not closed'
    return segments


def test_collected_archive_holds_exactly_the_recorded_results_files(golden):
    assert golden.archive_files() == GOLDEN_RESULTS


def test_collected_evidence_yields_all_twelve_metrics_and_the_nightly_profile(golden, tmp_path):
    measured = collect_measurements(golden.output, tmp_path / 'native')
    prefix = measured['profile_id'] + '.'
    keys = {metric['key'].removeprefix(prefix) for metric in measured['metrics']}
    assert all(metric['key'].startswith(prefix) for metric in measured['metrics'])
    assert keys == set(METRICS)
    assert measured['missing'] == []
    assert measured['profile_id'] == 'cpu120-c56f23067d78'


def test_every_stage_document_passes_and_baseline_keeps_its_boot_id(golden):
    documents = golden.documents()
    for stage in STAGE_DOCUMENTS:
        assert documents['results/' + stage + '.json']['status'] == 'pass', stage
    # load_baseline() reads a top-level boot_id from a passed baseline (INV-18).
    assert documents['results/baseline.json']['boot_id'] == 'golden-boot-before'


def test_golden_run_followed_the_nightly_stage_sequence(golden):
    assert tuple(golden.stage_sequence) == (
        'baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'network-server', 'network-server',
        'selftests', 'selftests', 'selftests', 'selftests', 'final-check', 'storage-after-reboot', 'final-check')


def test_frozen_fake_contract_is_unchanged():
    digests = {}
    for name in ('local_dut.py', 'device_stages.py'):
        for key, text in frozen_segments(FAKES / name).items():
            digests[key] = hashlib.sha256(text.encode('utf-8')).hexdigest()
    assert digests == FROZEN_FAKE_DIGESTS
