"""Focused hardware qualification using the same scenarios as the nightly."""
import pytest

from system_tests.checks.wifi import WifiConnectivityChecks

pytestmark = pytest.mark.fo_component('linux')


class TestWifiConnectivity(WifiConnectivityChecks):
    pass
