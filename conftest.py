"""Register adapters; the selected profile supplies collection data only."""
import pytest
from tests.profiles.qualification import LINUX_QUALIFICATION, MCU_QUALIFICATION, MCU_SYSTEM, MCU_UNITS, QUALIFICATION
from tests.profiles.mcu_recovery import MCU_RECOVERY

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
        'qualification-mcu-system': MCU_SYSTEM,
        'qualification-mcu-units': MCU_UNITS,
    }
    config._fone_profile = profiles.get(config.getoption('--fone-profile'))
    config._fone_product_selectors = tuple(selector for selection in QUALIFICATION + MCU_RECOVERY for selector in selection.tests)
