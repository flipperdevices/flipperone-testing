"""Linux smoke against the runtime prepared by fo-lab; no firmware selection."""
from reporting.steps import step
import pytest

from system_tests.checks.linux import LinuxDevices, assert_linux_identity

pytestmark = pytest.mark.fo_component('linux')


@step('Verify the prepared Linux runtime identity')
def test_prepared_linux_identity(suite, reporting, dut):
    identity = dut.linux.identity('smoke-identity')
    assert_linux_identity(identity, suite.expected, reporting)


class TestLinuxDevices(LinuxDevices):
    """All 21 built-in Linux device assertions, shared with integration."""
