"""Record the MCU continuity baseline for the selected profile."""
import allure
import pytest


@pytest.mark.fone_support
@allure.title('Record the MCU uptime baseline')
def test_mcu_uptime_baseline(record_mcu_uptime):
    record_mcu_uptime()
