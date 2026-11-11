"""Standalone programs carry their own copy of the kernel selftest list."""
from fone_testing.agents.linux import workloads as dut_runner
from fone_testing.domains.compute.selftests import SELFTESTS
from tests.framework.fakes.workload_bundle import builder


def test_standalone_copies_match_the_host_selftest_selection():
    # The DUT runner and the tool builder each run as one copied file, without
    # this package beside them, so neither can import the host definition.
    assert dut_runner.SELFTESTS == SELFTESTS
    assert builder.SELFTESTS == SELFTESTS
