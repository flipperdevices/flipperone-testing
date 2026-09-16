"""labgrid fixtures over the lease: `pytest tests/hw --lg-env "$(fo labgrid-env)"`.

The environment has one target per leased DUT (dut0, dut1, ...) with a
SerialDriver per UART, named like the UART, and an SSHDriver when the DUT has a
network. Tests ask for the interfaces they need and skip when the lease does
not include them, so the same suite runs against any FO_UARTS selection.
"""

import time

import pytest
from labgrid.driver import SerialDriver
from labgrid.exceptions import NoDriverFoundError
from pexpect import TIMEOUT


def pytest_addoption(parser):
    parser.addoption("--reboot", action="store_true",
                     help="run the tests that reset the CPU or the MCU through the probe (test_reboot.py)")


def pytest_configure(config):
    config.addinivalue_line("markers", "reboot: resets the CPU or the MCU through the probe; opt-in with --reboot")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--reboot"):
        return
    skip = pytest.mark.skip(reason="resets the DUT: run with --reboot in a job of its own")
    for item in items:
        if "reboot" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def duts(env):
    return [env.get_target(name) for name in env.config.get_targets()]


@pytest.fixture(scope="session")
def dut0(duts):
    return duts[0]


@pytest.fixture(scope="session")
def console(dut0):
    """console("probe-cli") -> active SerialDriver, or skip if not leased."""
    def get(name):
        try:
            return dut0.get_driver(SerialDriver, name=name)
        except NoDriverFoundError:
            pytest.skip(f"{name} is not part of this lease")
    return get


def read_for(console, seconds):
    """Everything the UART says within `seconds`, chatty or silent alike."""
    data = b""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            data += console.read(4096, timeout=min(0.5, left))
        except TIMEOUT:
            pass
    return data
