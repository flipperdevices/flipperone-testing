"""Explicit runtime transitions around the standalone MCU checks."""
import time

import allure
import pytest

pytestmark = pytest.mark.fone_support


@allure.title('Stop Linux and prepare standalone MCU testing')
def test_mcu_standalone_is_ready(suite, dut, checkpoint):
    dut.lab.switch_runtime('mcu-standalone')
    suite.mcu_uptime_before = dut.boot.uptime(checkpoint=checkpoint)
    suite.mcu_uptime_clock = time.monotonic()


@allure.title('Start Linux after standalone MCU testing')
def test_linux_returns_after_mcu_standalone(dut):
    dut.lab.switch_runtime('linux')
