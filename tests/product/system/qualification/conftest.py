"""Activate qualification fixtures only for cross-domain candidate checks."""
from fo_testing.pytest_plugin.qualification import (
    pytest_addoption,
    pytest_configure,
    pytest_collection_modifyitems,
    pytest_runtest_makereport,
    pytest_sessionfinish,
    nightly,
    nightly_guard,
    suite
)

__all__ = [
    "pytest_addoption", "pytest_configure", "pytest_collection_modifyitems",
    "pytest_runtest_makereport", "pytest_sessionfinish", "nightly", "nightly_guard", "suite",
]
