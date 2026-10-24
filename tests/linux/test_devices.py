"""Linux smoke against the runtime prepared by fo-lab; no firmware selection."""
import pytest

from system_tests.checks.linux import LinuxDevices

pytestmark = pytest.mark.fo_component('linux')


def test_prepared_linux_identity(suite):
    suite.identity(suite.expected, 'smoke-identity')


class TestLinuxDevices(LinuxDevices):
    """All 21 built-in Linux device assertions, shared with integration."""
