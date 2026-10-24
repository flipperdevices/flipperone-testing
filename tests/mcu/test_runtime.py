"""MCU smoke on a prepared lease, including explicit standalone mode."""
from reporting.steps import step
import time

import pytest

from nightly import mcu
from system_tests.checks.mcu import McuRuntimeChecks

pytestmark = pytest.mark.fo_component('mcu')


class TestMcuRuntime(McuRuntimeChecks):
    checkpoint = 'smoke'

    @step('Verify the prepared MCU identity')
    def test_prepared_mcu_identity(self, reporting, dut):
        dut.mcu.identity(checkpoint=self.checkpoint)

    @step('Verify the MCU embedded unit tests')
    def test_embedded_unit_tests(self, reporting, dut):
        dut.mcu.unit_tests(checkpoint=self.checkpoint)

    @step('Verify MCU uptime continuity')
    def test_uptime_continuity(self, suite, reporting, dut):
        after = dut.mcu.uptime(checkpoint=self.checkpoint)
        mcu.continuous_uptime(suite.mcu_uptime_before, after, time.monotonic() - suite.mcu_uptime_clock)
