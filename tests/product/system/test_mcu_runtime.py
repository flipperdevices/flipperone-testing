"""MCU smoke on a prepared lease, including explicit standalone mode."""
import allure
import time

import pytest

from tests.product.boot.assertions import continuous_uptime

pytestmark = pytest.mark.fo_platform('mcu')


class McuRuntimeChecks:
    @allure.epic('Platform')
    @allure.feature('MCU runtime diagnostics')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Runtime', level='Component',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
        interfaces=('CLI',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @pytest.mark.parametrize('check', ['heap', 'power', 'desktop'])
    @allure.title('MCU runtime health: {check}')
    def test_mcu_runtime(self, check, reporting, dut):
        operation = {'heap': dut.compute.heap, 'power': dut.power.status, 'desktop': dut.boot.desktop}[check]
        operation(checkpoint=self.checkpoint)


class TestMcuRuntime(McuRuntimeChecks):
    checkpoint = 'smoke'

    @allure.epic('Platform')
    @allure.feature('MCU runtime identity')
    @pytest.mark.fo_metadata(
        component='Firmware', suite='Identity', level='Component',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
        interfaces=('CLI',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @allure.title('Verify the prepared MCU identity')
    def test_prepared_mcu_identity(self, reporting, dut):
        dut.firmware.identity(checkpoint=self.checkpoint)

    @allure.epic('Platform')
    @allure.feature('Embedded firmware selftests')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Selftests', level='Component',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
        interfaces=('CLI',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @allure.title('Verify the MCU embedded unit tests')
    def test_embedded_unit_tests(self, reporting, dut):
        dut.firmware.unit_tests(checkpoint=self.checkpoint)

    @allure.epic('Platform')
    @allure.feature('MCU runtime continuity')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Runtime', level='Component',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
        interfaces=('CLI',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @allure.title('Verify MCU uptime continuity')
    def test_uptime_continuity(self, suite, reporting, dut):
        after = dut.boot.uptime(checkpoint=self.checkpoint)
        continuous_uptime(suite.mcu_uptime_before, after, time.monotonic() - suite.mcu_uptime_clock)
