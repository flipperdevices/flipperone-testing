"""Register existing runtime/resource fixtures without TestOps metadata policy."""
from fone_testing.pytest_plugin.options import pytest_addoption, pytest_configure, pytest_collection_modifyitems
from .runtime import _suite_controller, suite, dut, devices, host_usb_devices, checkpoint, pytest_runtest_makereport
from .wifi import wifi_aps, wifi_client
from .switch import switch_vlans

__all__ = ["pytest_addoption", "pytest_configure", "pytest_collection_modifyitems", "pytest_runtest_makereport", "_suite_controller", "suite", "dut", "devices", "host_usb_devices", "checkpoint", "wifi_aps", "wifi_client", "switch_vlans"]
