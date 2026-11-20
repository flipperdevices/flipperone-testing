"""Register adapters; the selected profile supplies collection data only."""
import pytest
from tests.profiles.qualification import LINUX_QUALIFICATION, MCU_QUALIFICATION, QUALIFICATION

pytest_plugins = (
    "fone_testing.pytest_plugin.reporting",
    "fone_testing.pytest_plugin.fixtures",
    "fone_testing.pytest_plugin.profile",
    "fone_testing.pytest_plugin.qualification",
)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    profiles = {
        'qualification': QUALIFICATION,
        'qualification-linux': LINUX_QUALIFICATION,
        'qualification-mcu': MCU_QUALIFICATION,
    }
    config._fone_profile = profiles.get(config.getoption('--fone-profile'))
    config._fone_product_selectors = tuple(selector for selection in QUALIFICATION for selector in selection.tests)
