"""Register existing runtime/resource fixtures without TestOps metadata policy."""
from fone_testing.pytest_plugin.options import pytest_addoption, pytest_configure, pytest_collection_modifyitems
from fone_testing.pytest_plugin.crashes import pytest_runtest_call
from .runtime import _suite_controller, suite, dut, lab, environment, devices, host_usb_devices, checkpoint, pytest_runtest_setup, pytest_runtest_makereport, after_teardown, pytest_runtest_teardown, pytest_sessionfinish
from .wifi import wifi_ap, wifi_client, wifi_peer, wifi_router

__all__ = ["pytest_addoption", "pytest_configure", "pytest_collection_modifyitems", "pytest_runtest_setup", "pytest_runtest_call", "pytest_runtest_makereport", "pytest_runtest_teardown", "pytest_sessionfinish", "after_teardown", "_suite_controller", "suite", "dut", "lab", "environment", "devices", "host_usb_devices", "checkpoint", "wifi_ap", "wifi_client", "wifi_peer", "wifi_router"]
