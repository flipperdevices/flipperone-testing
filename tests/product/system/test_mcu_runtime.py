"""MCU smoke on a prepared lease, including explicit standalone mode."""
import allure
import time

import pytest

from tests.product.boot.assertions import continuous_uptime

pytestmark = pytest.mark.fone_platform('mcu')


@allure.epic('Platform')
@pytest.mark.fone_metadata(
    component='MCU',
    suite='Runtime',
    level='Component',
    intent='Technical',
    primary_system='MCU Firmware',
    systems=('MCU Firmware',),
    interfaces=('CLI',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestMcuRuntime:
    @allure.feature('MCU runtime diagnostics')
    @pytest.mark.parametrize('check', ['heap', 'power', 'desktop'])
    @allure.title('MCU runtime health: {check}')
    def test_mcu_runtime(self, check, reporting, dut, checkpoint):
        operation = {'heap': dut.compute.heap, 'power': dut.power.status, 'desktop': dut.boot.desktop}[check]
        operation(checkpoint=checkpoint)

    @allure.feature('MCU runtime identity')
    @pytest.mark.fone_metadata(component='Firmware', suite='Identity')
    @allure.title('Verify the prepared MCU identity')
    def test_prepared_mcu_identity(self, reporting, dut, checkpoint):
        dut.firmware.identity(checkpoint=checkpoint)

    @allure.feature('Embedded firmware selftests')
    @pytest.mark.fone_metadata(suite='Selftests')
    @allure.title('Verify the MCU embedded unit tests')
    def test_embedded_unit_tests(self, reporting, dut, checkpoint):
        dut.firmware.unit_tests(checkpoint=checkpoint)

    @allure.feature('MCU runtime continuity')
    @allure.title('Verify MCU uptime continuity')
    def test_uptime_continuity(self, suite, reporting, dut, checkpoint):
        after = dut.boot.uptime(checkpoint=checkpoint)
        continuous_uptime(suite.mcu_uptime_before, after, time.monotonic() - suite.mcu_uptime_clock)
