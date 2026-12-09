"""Recorded workload facts; requesting a fixture never writes or reboots the DUT."""
from fone_testing.sdk import Dut
from dataclasses import dataclass

import pytest

from fone_testing.platforms.linux.client import LinuxIdentity


@dataclass
class UfsWrite:
    result: dict | None = None
    error: str | None = None


@dataclass
class PlannedReboot:
    before: LinuxIdentity | None = None
    after: LinuxIdentity | None = None
    error: str | None = None


@dataclass
class WorkloadObservations:
    linux_before: LinuxIdentity | None = None
    baseline: dict | None = None
    ufs_write: UfsWrite | None = None
    reboot: PlannedReboot | None = None


@pytest.fixture(scope='session')
def workload_observations() -> WorkloadObservations:
    return WorkloadObservations()


@pytest.fixture
def expected_linux_identity(suite):
    return suite.expected


@pytest.fixture
def linux_identity(dut: Dut, checkpoint, workload_observations):
    identity = dut.linux.identity(checkpoint)
    if checkpoint == 'before' and workload_observations.linux_before is None:
        workload_observations.linux_before = identity
    return identity


@pytest.fixture
def linux_before_workloads(workload_observations):
    # Never create a fresh baseline after the workloads have already run.
    return workload_observations.linux_before


@pytest.fixture
def workload_baseline(workload_observations):
    return workload_observations.baseline


@pytest.fixture
def ufs_write(workload_observations):
    return workload_observations.ufs_write


@pytest.fixture
def planned_reboot(workload_observations):
    return workload_observations.reboot


@pytest.fixture(scope='session')
def retained_ufs_storage(_suite_controller):
    """Keep the original file across cases; release it before controller teardown."""
    resources = _suite_controller.resources
    storage = _suite_controller.dut.linux.storage
    try:
        yield storage
    finally:
        import time
        deadline = resources.deadline
        try:
            resources.deadline = max(deadline, time.time() + 30)
            storage.cleanup_reference()
        finally:
            resources.deadline = deadline
