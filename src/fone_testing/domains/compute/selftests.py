"""The kernel selftests of a qualification run; host code imports this definition.

The kselftest scenario, which validates the requested binary on the DUT, and the tool
builder (infrastructure/builds/workloads.py) each run as copied files without this
package, so they carry their own copy. tests/framework/unit/test_selftest_selection.py
keeps them equal.
"""
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
