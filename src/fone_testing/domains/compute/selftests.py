"""The kernel selftests of a qualification run; host code imports this definition.

The DUT runner (agents/linux/workloads.py) and the tool builder
(infrastructure/builds/workloads.py) each run as one copied file, so they carry
their own copy. tests/framework/unit/test_selftest_selection.py keeps them equal.
"""
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
