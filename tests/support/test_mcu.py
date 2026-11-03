"""Record the MCU continuity baseline for the selected profile."""
import time
import allure
import pytest


@pytest.mark.fone_support
@allure.title('Record the MCU uptime baseline')
def test_mcu_uptime_baseline(suite, reporting, dut, checkpoint):
    # A failed capture must not leave the earlier standalone baseline available
    # under the later Linux checkpoint's continuity contract.
    for name in ('mcu_uptime_before', 'mcu_uptime_clock'):
        if hasattr(suite, name):
            delattr(suite, name)
    suite.mcu_uptime_before = dut.boot.uptime(checkpoint=checkpoint)
    suite.mcu_uptime_clock = time.monotonic()
