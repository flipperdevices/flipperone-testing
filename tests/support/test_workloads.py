"""Qualification workload preparation and provenance."""
import os
import allure
import pytest
from fone_testing.runtime.errors import Failure


@pytest.mark.fone_support
@allure.title('Verify workload tools match the selected kernel')
def test_tool_bundle_matches_selected_kernel(suite, reporting, dut):
    if os.getenv('FONE_NIGHTLY_TOOLS_OUTCOME', 'success') != 'success':
        raise Failure('Workload tool preparation failed; see the workflow build-tools step')
    dut.workloads.validate_bundle(suite.provenance['kernel']['revision'])


@pytest.mark.fone_support
@allure.title('Prepare workload tools and record the baseline')
def test_workload_tools_and_baseline(suite, reporting, dut):
    dut.workloads.install(suite.provenance['kernel']['revision'])
    dut.workloads.baseline()
