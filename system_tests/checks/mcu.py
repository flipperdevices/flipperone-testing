"""MCU runtime assertions shared by smoke and integration."""
import pytest
from nightly import mcu


class McuRuntimeChecks:
    @pytest.mark.parametrize('check', ['heap', 'power', 'desktop'])
    def test_mcu_runtime(self, suite, check):
        command, parser = {'heap': ('free', mcu.heap), 'power': ('power info', mcu.power),
                           'desktop': ('desktop get_run_app', getattr(suite, 'desktop_parser', mcu.desktop))}[check]
        suite.mcu_check(command, parser, checkpoint=self.checkpoint)
