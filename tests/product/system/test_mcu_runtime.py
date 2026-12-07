"""MCU smoke on a prepared lease, including explicit standalone mode."""
import allure
import time

import pytest

from tests.product.boot.assertions import continuous_uptime
from tests.product.board_expectations import BATTERY_MV, BATTERY_C, CHARGER_C

pytestmark = pytest.mark.fone_platform('mcu')

STACK_HEADROOM_BYTES = 64
CPU_CONTROL_APPS = ('cpu_app_start', 'cpu_app_maskrom')


@allure.epic('Platform')
@pytest.mark.fone_metadata(
    test_type='Functional',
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
    @pytest.mark.parametrize('check', [
        pytest.param('heap', marks=pytest.mark.fone_metadata(test_type='Non-functional')),
        'desktop',
    ])
    @allure.title('MCU runtime health: {check}')
    def test_mcu_runtime(self, check, reporting, dut, checkpoint, mcu_log_evidence):
        operation = {'heap': dut.compute.heap, 'desktop': dut.boot.desktop}[check]
        operation(checkpoint=checkpoint)

    @allure.feature('MCU runtime diagnostics')
    @allure.title('Verify every MCU thread keeps stack headroom')
    @pytest.mark.fone_metadata(test_type='Non-functional')
    def test_thread_stack_headroom(self, reporting, dut, checkpoint):
        threads = dut.compute.threads(checkpoint=checkpoint)['threads']
        with reporting.step(f'Verify every thread kept at least {STACK_HEADROOM_BYTES} bytes of its stack free'):
            low = [row for row in threads if row['stack_min_free'] < STACK_HEADROOM_BYTES]
            assert not low, f'MCU threads below {STACK_HEADROOM_BYTES} free stack bytes: {low}'

    @allure.feature('MCU power readings')
    @pytest.mark.fone_metadata(component='Battery')
    @allure.title('Verify MCU battery and charger readings are within limits')
    def test_power_readings_within_limits(self, reporting, dut, checkpoint):
        readings = dut.power.readings(checkpoint=checkpoint)
        for name, (low, high) in {'BAT.voltage': BATTERY_MV, 'BAT.NTC': BATTERY_C,
                                  'charger.temperature': CHARGER_C}.items():
            with reporting.step(f'Verify {name} is within {low}..{high}'):
                reading = readings[name]
                assert reading is not None, f'{name} not reported by the MCU'
                assert low <= reading <= high, f'{name} {reading} outside {low}..{high}'

    @allure.feature('MCU applications')
    @allure.title('Verify the MCU registers the CPU control applications')
    def test_cpu_control_apps_registered(self, reporting, dut, checkpoint):
        apps = dut.firmware.apps(checkpoint=checkpoint)
        with reporting.step('Verify cpu_app_start and cpu_app_maskrom are registered'):
            missing = [appid for appid in CPU_CONTROL_APPS if appid not in apps]
            assert not missing, f'MCU applications missing: {missing}'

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
    @pytest.mark.fone_metadata(test_type='Non-functional')
    def test_uptime_continuity(self, suite, reporting, dut, checkpoint):
        with reporting.step('Verify an MCU uptime baseline was recorded earlier in this run'):
            assert hasattr(suite, 'mcu_uptime_before') and hasattr(suite, 'mcu_uptime_clock'), (
                'MCU continuity baseline unavailable: ' + getattr(suite, 'mcu_uptime_baseline_error', 'not recorded'))
        after = dut.boot.uptime(checkpoint=checkpoint)
        with reporting.step('Verify MCU uptime grew by the elapsed host time, within 5 s'):
            continuous_uptime(suite.mcu_uptime_before, after, time.monotonic() - suite.mcu_uptime_clock)
