"""Register existing runtime/resource fixtures without TestOps metadata policy."""
from fone_testing.pytest_plugin.options import pytest_addoption, pytest_configure, pytest_collection_modifyitems
from .runtime import suite, dut, devices, host_usb_devices, checkpoint
from .wifi import wifi_aps, wifi_client

__all__ = ["pytest_addoption", "pytest_configure", "pytest_collection_modifyitems", "suite", "dut", "devices", "host_usb_devices", "checkpoint", "wifi_aps", "wifi_client"]
