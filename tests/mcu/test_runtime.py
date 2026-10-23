"""MCU smoke on a prepared lease, including explicit standalone mode."""
import time

import pytest

from nightly import mcu
from system_tests.checks.mcu import McuRuntimeChecks

pytestmark = pytest.mark.fo_component('mcu')


class TestMcuRuntime(McuRuntimeChecks):
    checkpoint = 'smoke'

    def test_prepared_mcu_identity(self, suite):
        suite.check_mcu_identity(checkpoint=self.checkpoint)

    def test_embedded_unit_tests(self, suite):
        suite.mcu_check('unit_tests', mcu.unit_tests, checkpoint=self.checkpoint, timeout=60)

    def test_uptime_continuity(self, suite):
        after = suite.mcu_check('uptime', mcu.uptime, checkpoint=self.checkpoint)
        mcu.continuous_uptime(suite.mcu_uptime_before, after, time.monotonic() - suite.mcu_uptime_clock)
