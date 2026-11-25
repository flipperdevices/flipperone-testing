"""Standalone programs carry their own copy of the kernel selftest list."""
from fone_testing.domains.compute.selftests import SELFTESTS
from tests.framework.fakes import scenario_loader
from tests.framework.fakes.workload_bundle import builder


def test_standalone_copies_match_the_host_selftest_selection():
    # The kselftest scenario and the tool builder each run as copied files, without
    # this package beside them, so neither can import the host definition.
    assert scenario_loader.load('kselftest').SELFTESTS == SELFTESTS
    assert builder.SELFTESTS == SELFTESTS
