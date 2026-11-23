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
import json
import tarfile
from unittest import mock

import pytest

from fone_testing.execution.nightly import main as nightly_main
from fone_testing.execution.profiles import WORKLOAD_PARAMETERS
from fone_testing.reporting.allure.inputs import EvidenceError
from fone_testing.reporting.allure.measurements import Measurements
from tests.framework.fakes.device_stages import run_golden_nightly

# The hash of the declared WORKLOAD_PARAMETERS (canonical JSON, sha256, 12 hex digits).
DECLARED_PROFILE = 'cpu120-c56f23067d78'
# The parameters derived from the cpu.json, memory.json and storage.json argv alone:
# no declared parameters and no iperf documents.
ARGV_PROFILE = 'cpu120-ffa43517dfef'


@pytest.fixture(scope='module')
def golden(tmp_path_factory):
    return run_golden_nightly(tmp_path_factory.mktemp('golden'))


def evidence_root(golden, root, summary, cpu_argv=None):
    """An evidence root holding only the archive's results/ tree and the given summary.json."""
    with tarfile.open(golden.output / 'dut-evidence.tar.gz', 'r:gz') as archive:
        archive.extractall(root / 'dut-evidence', filter='data')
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


def test_launcher_and_measurement_profile_ids_are_equal(golden, tmp_path):
    # P-02, INV-03: the id the launcher passes equals the id the report computes.
    with mock.patch('fone_testing.reporting.allure.run.main', return_value=0) as pytest_main:
        nightly_main(['--candidate-dir', str(tmp_path / 'candidate'), '--output', str(tmp_path / 'output')])
    options = pytest_main.call_args.args[0]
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
