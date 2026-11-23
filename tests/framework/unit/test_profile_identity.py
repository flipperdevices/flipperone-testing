"""PIN-02: the workload profile id, the history identity of every Nightly test.

Research pin test P-02 with INV-03, INV-04 and INV-17. The launcher passes
``--fone-workload-profile`` computed from ``WORKLOAD_PARAMETERS``; the report computes
the id again from the evidence (declared parameters in summary.json, then what the
device documents executed). Both must agree, or every Nightly test starts a new
history and the report build fails (Pitfall 1). The evidence comes from today's device
stage code through the real host path (tests/framework/fakes/device_stages.py).

These pins are frozen for the milestone. Never edit a pinned id or the
``WORKLOAD_PARAMETERS`` literal below to make a later phase pass: a change here is a
change of the history identity of every Nightly test and needs an owner decision.
"""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
from unittest import mock

import pytest

from fone_testing.execution import nightly as nightly_module
from fone_testing.execution.nightly import main as nightly_main
from fone_testing.execution.profiles import WORKLOAD_PARAMETERS
from fone_testing.reporting.allure.inputs import EvidenceError
from fone_testing.reporting.allure import run as allure_run
from fone_testing.reporting.allure.measurements import Measurements
from tests.framework.fakes import frozen
from tests.framework.fakes.device_stages import run_golden_nightly
from tests.framework.fakes.frozen import guard, nightly, stage_tools, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.nightly import NIGHTLY_SEQUENCE
from tests.framework.fakes.frozen.stage_tools import unfrozen_fakes

FROZEN = Path(frozen.__file__).parent

# The hash of the declared WORKLOAD_PARAMETERS (canonical JSON, sha256, 12 hex digits).
DECLARED_PROFILE = 'cpu120-c56f23067d78'
# The parameters derived from the cpu.json, memory.json and storage.json argv alone:
# no declared parameters and no iperf documents.
ARGV_PROFILE = 'cpu120-ffa43517dfef'


# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'nightly.py': '18f797c5538587a130899eb4544142335276d953345958feddc26bfaedf86f80',
    'stage_tools.py': 'd2888b2d754df5d0aec1b7436226abc26d518430d600bd4455c5fc91bfdde7c9',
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


def evidence_root(golden, root, summary, cpu_argv=None):
    """An evidence root holding only the archive's results/ tree and the given summary.json."""
    with tarfile.open(golden.output / 'dut-evidence.tar.gz', 'r:gz') as archive:
        # The 'data' filter exists from Python 3.11.4 on; the archive is our own golden output.
        data_filter = getattr(tarfile, 'data_filter', None)
        archive.extractall(root / 'dut-evidence', **({'filter': data_filter} if data_filter else {}))
    assert (root / 'dut-evidence/results/cpu.json').is_file()
    (root / 'summary.json').write_text(json.dumps(summary))
    if cpu_argv is not None:
        path = root / 'dut-evidence/results/cpu.json'
        document = json.loads(path.read_text())
        document['argv'] = cpu_argv
        path.write_text(json.dumps(document))
    return root


def undeclared_summary(golden):
    """The golden summary.json reduced to its timestamps: no ``workload_parameters``."""
    summary = json.loads((golden.output / 'summary.json').read_text())
    assert 'workload_parameters' in summary
    return {'started_at': summary['started_at'], 'finished_at': summary['finished_at']}


def test_workload_parameters_are_unchanged():
    # INV-17: one changed value resets the history of every Nightly test.
    assert WORKLOAD_PARAMETERS == {
        'cpu': {'seconds': 120, 'workers': 'all', 'method': 'all', 'verify': True},
        'memory': {'budget_seconds': 60, 'vm_seconds': 45, 'vm_workers': 2, 'vm_total_mib': 512,
                   'verify': True, 'memtester_mib': 16, 'memtester_iterations': 1},
        'storage': {'budget_seconds': 60, 'size_mib': 128, 'verification': 'crc32c-full-write-read'},
        'network': {'seconds_per_direction': 60, 'directions': ['forward', 'reverse']},
    }


def launcher_options(tmp_path):
    """The options the Nightly launcher hands its pytest wrapper; nothing is ever started.

    The wrapper is replaced in its own module and wherever the launcher module holds it.
    Should it still be reached by another way, every process start and pytest.main are
    refused for the duration, so this pin can never start a real qualification run.
    """
    calls = []

    def record(options):
        calls.append(list(options))
        return 0

    refused = AssertionError('the launcher pin must not start a process or a pytest session')
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(subprocess, 'Popen', side_effect=refused))
        for name in ('system', 'execv', 'execve', 'execvp', 'execvpe', 'posix_spawn', 'posix_spawnp'):
            if hasattr(os, name):
                stack.enter_context(mock.patch.object(os, name, side_effect=refused))
        stack.enter_context(mock.patch.object(pytest, 'main', side_effect=refused))
        wrapper = allure_run.main
        stack.enter_context(mock.patch.object(allure_run, 'main', record))
        for name, value in list(vars(nightly_module).items()):
            if value is wrapper:
                stack.enter_context(mock.patch.object(nightly_module, name, record))
        nightly_main(['--candidate-dir', str(tmp_path / 'candidate'), '--output', str(tmp_path / 'output')])
    assert len(calls) == 1, calls
    return calls[0]


def test_launcher_and_measurement_profile_ids_are_equal(golden, tmp_path):
    # P-02, INV-03: the id the launcher passes equals the id the report computes.
    options = launcher_options(tmp_path)
    assert options.count('--fone-workload-profile') == 1
    launcher = options[options.index('--fone-workload-profile') + 1]
    measured = Measurements(golden.output).profile_id
    assert launcher == DECLARED_PROFILE
    assert measured == DECLARED_PROFILE


def test_device_documents_without_declared_parameters_give_the_argv_profile(golden, tmp_path):
    # INV-04: without declared parameters the id comes from what the device executed.
    root = evidence_root(golden, tmp_path, undeclared_summary(golden))
    assert not list(root.glob('iperf-*.json'))
    assert Measurements(root).profile_id == ARGV_PROFILE


def test_wrapper_argv_gives_an_unknown_profile(golden, tmp_path):
    # INV-04: a launcher argv without --timeout carries no CPU seconds.
    root = evidence_root(golden, tmp_path, undeclared_summary(golden),
                         cpu_argv=['dut_runner.py', 'cpu', '--seconds', '120'])
    assert Measurements(root).profile_id.startswith('unknown-')


def test_disagreeing_cpu_timeout_is_an_evidence_error(golden, tmp_path):
    # INV-04: declared 120 s against an executed --timeout 150s is invalid evidence.
    summary = json.loads((golden.output / 'summary.json').read_text())
    argv = json.loads(golden.text('results/cpu.json'))['argv']
    assert argv[argv.index('--timeout') + 1] == '120s'
    argv[argv.index('--timeout') + 1] = '150s'
    root = evidence_root(golden, tmp_path, summary, cpu_argv=argv)
    with pytest.raises(EvidenceError):
        Measurements(root)


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()
