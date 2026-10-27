"""Register adapters; the selected profile supplies collection data only."""
import pytest
from tests.profiles.qualification import QUALIFICATION

pytest_plugins = (
    "fone_testing.pytest_plugin.reporting",
    "fone_testing.pytest_plugin.fixtures",
    "fone_testing.pytest_plugin.profile",
    "fone_testing.pytest_plugin.qualification",
)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    config._fone_profile = QUALIFICATION if config.getoption('--fone-profile') == 'qualification' else None
