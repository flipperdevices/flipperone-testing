"""Record the MCU continuity baseline for the selected profile."""
import time
import allure
import pytest


@pytest.mark.fone_support
@allure.title('Record the MCU uptime baseline')
def test_mcu_uptime_baseline(suite, reporting, dut, checkpoint):
    suite.mcu_uptime_before = dut.boot.uptime(checkpoint=checkpoint)
    suite.mcu_uptime_clock = time.monotonic()
