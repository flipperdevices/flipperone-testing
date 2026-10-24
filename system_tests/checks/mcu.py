"""MCU runtime assertions shared by smoke and integration."""
from reporting.steps import step
import pytest
from nightly import mcu


class McuRuntimeChecks:
    @pytest.mark.parametrize('check', ['heap', 'power', 'desktop'])
    @step('Verify MCU runtime health')
    def test_mcu_runtime(self, check, reporting, dut):
        operation = {'heap': dut.mcu.heap, 'power': dut.mcu.power, 'desktop': dut.mcu.desktop}[check]
        operation(checkpoint=self.checkpoint)
