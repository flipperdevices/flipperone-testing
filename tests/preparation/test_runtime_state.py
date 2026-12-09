"""Explicit runtime transitions around the standalone MCU checks."""
from fone_testing.sdk import Lab
import allure
import pytest

pytestmark = pytest.mark.fone_support


@allure.title('Stop Linux and prepare standalone MCU testing')
def test_mcu_standalone_is_ready(record_mcu_uptime, mcu_observations, mcu_continuity_window, lab: Lab):
    mcu_observations.baselines.pop(mcu_continuity_window, None)
    lab.switch_runtime('mcu-standalone')
    record_mcu_uptime()


@allure.title('Start Linux after standalone MCU testing')
def test_linux_returns_after_mcu_standalone(lab: Lab):
    lab.switch_runtime('linux')
