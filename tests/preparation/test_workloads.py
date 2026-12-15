"""Qualification workload preparation and provenance."""
from fone_testing.sdk import Dut
import os
from pathlib import Path
import allure
import pytest
from tests.linux.workloads.assertions import completed
from fone_testing.runtime.errors import Failure
from tests.linux.compute.selftests import SELFTESTS


def assert_selected_selftests(manifest, reporting):
    with reporting.step('Verify the tool bundle contains the selected kernel selftests'):
        paths = [row['path'] for row in manifest.get('selftests', [])]
        assert len(paths) == len(set(paths)), paths
        assert set(paths) == {'selftests/' + binary for binary in SELFTESTS}, paths


@pytest.mark.fone_support
@allure.title('Verify workload tools match the selected kernel')
def test_tool_bundle_matches_selected_kernel(suite, reporting, dut: Dut):
    if os.getenv('FONE_NIGHTLY_TOOLS_OUTCOME', 'success') != 'success':
        raise Failure('Workload tool preparation failed; see the workflow build-tools step')
    manifest = dut.linux.workloads.bundle(Path(suite.args.tools_dir))
    assert_selected_selftests(manifest, reporting)
    with reporting.step('Verify workload tools match the selected kernel revision'):
        assert manifest.get('kernel_revision') == suite.provenance['kernel']['revision'], manifest


@pytest.mark.fone_support
@allure.title('Prepare workload tools and record the baseline')
def test_workload_tools_and_baseline(suite, dut: Dut, workload_observations, reporting):
    observed = workload_observations
    with reporting.step('Prepare workload tools and capture the original Linux identity'):
        assert observed.reboot is None, 'Cannot create a workload baseline after the planned reboot'
        if observed.linux_before is None:
            observed.linux_before = dut.linux.identity('before-workloads')
        tools_dir = Path(suite.args.tools_dir)
        manifest = dut.linux.workloads.bundle(tools_dir)
        assert_selected_selftests(manifest, reporting)
        assert manifest.get('kernel_revision') == suite.provenance['kernel']['revision'], manifest
        workloads = Path(__file__).parents[1] / 'linux/workloads'
        dut.linux.workloads.install(tools_dir, runner=workloads / 'workload_agent.py',
                                    support_files=(workloads / 'workload_parameters.py',))
        observed.baseline = dut.linux.workloads.baseline()
    completed(observed.baseline, reporting)
