"""PIN-03: the golden results listing and all twelve metrics of today's Nightly evidence.

Research pin tests P-03 and P-04. Today's device stage code runs every Nightly workload
stage through the real host path (domain call, ``Workloads._stage``, ``Commands.run``)
with fake tools (tests/framework/fakes/device_stages.py); the real ``Suite.collect``
archives ``results/`` and the report reads that archive. These pins are frozen for the
milestone: a later phase that has to edit one is changing the report contract.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from fone_testing.reporting.allure.metric_definitions import METRICS
from fone_testing.reporting.allure.workload_metrics import collect_measurements
from tests.framework.fakes import frozen
from tests.framework.fakes.device_stages import run_golden_nightly
from tests.framework.fakes.frozen import guard, nightly, stage_tools, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.nightly import BOOT_BEFORE, NIGHTLY_SEQUENCE
from tests.framework.fakes.frozen.stage_tools import TOOL_SOURCE, unfrozen_fakes

FROZEN = Path(frozen.__file__).parent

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

# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'nightly.py': '255cb45c76c545579d8a24e7adcc2e7b5e87a22e8519b2af44287886152c95e0',
    'stage_tools.py': 'e232f9ee81bf04ea9f478a30ab5d325a03a4d5dae0c5b87a377dc320077c447f',
    'sudo_shim.py': '6164b4192acbcbd7448ad97f3ec5632d17a7c69fa3bbb5ab9b3c533ebb4817bb',
}
FROZEN_MODULES = (frozen, guard, nightly, stage_tools, sudo_shim)

STAGE_DOCUMENTS = ('baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'network-server',
                   'selftests', 'final-check', 'storage-after-reboot')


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


# The value of every metric that the frozen fake inputs (frozen/stage_tools.py, frozen/nightly.py)
# determine. memory.duration_seconds is measured, so it is bounded instead: the 0.3 s vm stress
# at least, the 60 s stage budget at most.
GOLDEN_VALUES = {
    'cpu.bogo_ops_per_second': 990.93, 'cpu.peak_temperature_c': 45.0,
    'ufs.write_mib_s': 20.0, 'ufs.read_mib_s': 30.0,
    'ethernet.forward_mbit_s': 940.0, 'ethernet.reverse_mbit_s': 930.0,
    'diagnostics.i2c_recoveries': 1, 'diagnostics.battery_errors': 2, 'diagnostics.rx_drops': 3,
    'diagnostics.tcp_retransmits_forward': 8, 'diagnostics.tcp_retransmits_reverse': 12,
}


def test_collected_evidence_gives_the_values_the_frozen_inputs_determine(golden, tmp_path):
    measured = collect_measurements(golden.output, tmp_path / 'native')
    prefix = measured['profile_id'] + '.'
    values = {metric['key'].removeprefix(prefix): metric['value'] for metric in measured['metrics']}
    assert {key: values.get(key) for key in GOLDEN_VALUES} == GOLDEN_VALUES
    assert 0.3 <= values['memory.duration_seconds'] < 60, values['memory.duration_seconds']


def test_the_dut_is_left_clean(golden):
    # Nothing of the removable stage stays on the card (its fio scratch directory is gone)...
    assert sorted(Path(golden.removable_mount).iterdir()) == []
    # ...and every directory of the evidence archive holds at least one archived file.
    members = golden.members()
    files = [member.name for member in members if member.isfile()]
    for member in members:
        if member.isdir() and member.name.rstrip('/') not in ('.', './results'):
            assert any(name.startswith(member.name.rstrip('/') + '/') for name in files), member.name


def test_every_stage_document_passes_and_baseline_keeps_its_boot_id(golden):
    documents = golden.documents()
    for stage in STAGE_DOCUMENTS:
        assert documents['results/' + stage + '.json']['status'] == 'pass', stage
    # load_baseline() reads a top-level boot_id from a passed baseline (INV-18).
    assert documents['results/baseline.json']['boot_id'] == BOOT_BEFORE == 'golden-boot-before'


def test_golden_run_followed_the_nightly_stage_sequence(golden):
    assert tuple(golden.stage_sequence) == (
        'baseline', 'cpu', 'memory', 'storage', 'storage-removable', 'network-server', 'network-server',
        'selftests', 'selftests', 'selftests', 'selftests', 'final-check', 'storage-after-reboot', 'final-check')


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()


def test_background_stand_ins_cannot_signal_any_process(golden):
    # The host started both iperf3 servers in the background; their stand-ins are no
    # processes, so any signal by pid must fail rather than reach this user's processes
    # (pid -1) or init (pid 1). Signal 0 keeps the check harmless even if it regresses.
    assert len(golden.background) >= 1
    for process in golden.background:
        with pytest.raises(TypeError):
            os.kill(process.pid, 0)
        with pytest.raises(TypeError):
            os.kill(-process.pid, 0)
        with pytest.raises(TypeError):
            os.killpg(process.pid, 0)
        with pytest.raises(AssertionError):
            process.send_signal(signal.SIGTERM)


@pytest.mark.parametrize('tool', ['stress-ng', 'memtester', 'fio', 'iperf3'])
def test_fake_workload_tools_answer_the_version_preflight(tmp_path, tool):
    # Not a pin of the product: the frozen fakes must survive a tools preflight (TOOL-02).
    fake = tmp_path / 'bin' / tool
    fake.parent.mkdir()
    fake.write_text('#!' + sys.executable + '\n' + TOOL_SOURCE)
    fake.chmod(0o755)
    proc = subprocess.run([str(fake), '--version'], env={'FONE_FAKE_ROOT': str(tmp_path), 'PATH': os.defpath},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout.strip(), proc.stdout + proc.stderr
    event, = [json.loads(line) for line in (tmp_path / 'tool-events.jsonl').read_text().splitlines()]
    assert event['version'] is True


def test_fake_fio_rejects_an_argv_without_a_job(tmp_path):
    fake = tmp_path / 'bin' / 'fio'
    fake.parent.mkdir()
    fake.write_text('#!' + sys.executable + '\n' + TOOL_SOURCE)
    fake.chmod(0o755)
    proc = subprocess.run([str(fake), '--showcmd'], env={'FONE_FAKE_ROOT': str(tmp_path), 'PATH': os.defpath},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2 and 'Traceback' not in proc.stderr, proc.stderr
