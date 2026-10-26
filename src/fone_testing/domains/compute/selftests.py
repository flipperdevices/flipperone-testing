"""Kernel selftest selection shared with the standalone DUT runner."""
SELFTESTS = (
    "pidfd/pidfd_open_test",
    "membarrier/membarrier_test_single_thread",
    "membarrier/membarrier_test_multi_thread",
    "rseq/basic_test",
)
