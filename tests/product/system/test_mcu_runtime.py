"""MCU smoke on a prepared lease, including explicit standalone mode."""
from fone_testing.sdk import Dut
import allure
import time

import pytest

from tests.product.firmware.assertions import assert_mcu_identity, assert_embedded_tests
from fone_testing.platforms.mcu.power_response import measured, READINGS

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
    def test_mcu_runtime(self, check, reporting, dut: Dut, checkpoint, mcu_log_evidence, mcu_runtime_mode, begin_mcu_observations):
        begin_mcu_observations()
        operation = {'heap': dut.mcu.heap, 'desktop': dut.mcu.desktop}[check]
        value = operation(checkpoint=checkpoint)
        with reporting.step('Verify MCU heap accounting' if check == 'heap' else 'Verify the expected MCU desktop mode'):
            if check == 'heap':
                free, total, minimum, block = (value[name] for name in
                    ('Free heap size', 'Total heap size', 'Minimum heap size', 'Maximum heap block'))
                assert 0 < minimum <= free <= total and 0 < block <= free, value
            else:
                if mcu_runtime_mode == 'mcu-standalone':
                    assert value['running_app'] is None, value
                elif mcu_runtime_mode == 'mcu':
                    assert value['running_app'] is None or value['running_app'] in CPU_CONTROL_APPS, value
                else:
                    assert value['running_app'] in CPU_CONTROL_APPS, value

    @allure.feature('MCU runtime diagnostics')
    @allure.title('Verify every MCU thread keeps stack headroom')
    @pytest.mark.fone_metadata(test_type='Non-functional')
    def test_thread_stack_headroom(self, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        threads = dut.mcu.threads(checkpoint=checkpoint)['threads']
        with reporting.step(f'Verify every thread kept at least {STACK_HEADROOM_BYTES} bytes of its stack free'):
            assert threads, 'No MCU threads were reported'
            assert all(row['stack_min_free'] <= row['stack'] for row in threads), threads
            low = [row for row in threads if row['stack_min_free'] < STACK_HEADROOM_BYTES]
            assert not low, f'MCU threads below {STACK_HEADROOM_BYTES} free stack bytes: {low}'

    @allure.feature('MCU power readings')
    @pytest.mark.fone_metadata(component='Battery')
    @allure.title('Verify MCU battery and charger readings are within limits')
    def test_power_readings_within_limits(self, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        value = dut.mcu.power_status(checkpoint=checkpoint)
        readings = {name: measured(value, name) for name in READINGS}
        with reporting.step('Verify battery percentage and reported voltage are consistent'):
            assert readings['BAT.level'] is None or 0 <= readings['BAT.level'] <= 100, value
            assert readings['BAT.voltage'] is None or readings['BAT.voltage'] > 0, value
        for name, (low, high) in {'BAT.voltage': BATTERY_MV, 'BAT.NTC': BATTERY_C,
                                  'charger.temperature': CHARGER_C}.items():
            with reporting.step(f'Verify {name} is within {low}..{high}'):
                reading = readings[name]
                assert reading is not None, f'{name} not reported by the MCU'
                assert low <= reading <= high, f'{name} {reading} outside {low}..{high}'

    @allure.feature('MCU applications')
    @allure.title('Verify the MCU registers the CPU control applications')
    def test_cpu_control_apps_registered(self, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        apps = dut.mcu.apps(checkpoint=checkpoint)
        with reporting.step('Verify cpu_app_start and cpu_app_maskrom are registered'):
            missing = [appid for appid in CPU_CONTROL_APPS if appid not in apps]
            assert not missing, f'MCU applications missing: {missing}'

    @allure.feature('MCU runtime identity')
    @pytest.mark.fone_metadata(component='Firmware', suite='Identity')
    @allure.title('Verify the prepared MCU identity')
    def test_prepared_mcu_identity(self, reporting, dut: Dut, checkpoint, expected_mcu_identity, prepared_mcu_uid, begin_mcu_observations):
        begin_mcu_observations()
        value = dut.mcu.identity(checkpoint=checkpoint)
        assert_mcu_identity(value, expected_mcu_identity, prepared_mcu_uid, reporting)

    @allure.feature('Embedded firmware selftests')
    @pytest.mark.fone_metadata(suite='Selftests')
    @allure.title('Verify the MCU embedded unit tests')
    def test_embedded_unit_tests(self, reporting, dut: Dut, checkpoint, begin_mcu_observations, mcu_units_preparation):
        mcu_units_preparation()
        begin_mcu_observations()
        assert_embedded_tests(dut.mcu.unit_tests(checkpoint=checkpoint), reporting)

    @allure.feature('MCU runtime continuity')
    @allure.title('Verify MCU uptime continuity')
    @pytest.mark.fone_metadata(test_type='Non-functional')
    def test_uptime_continuity(self, mcu_observations, mcu_continuity_window, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        before = mcu_observations.baselines.get(mcu_continuity_window)
        with reporting.step('Verify an MCU uptime baseline was recorded earlier in this run'):
            assert before is not None, 'MCU continuity baseline was not recorded for this interval'
            assert before.seconds is not None and before.clock is not None, (
                'MCU continuity baseline unavailable: ' + str(before.error))
        after = dut.mcu.uptime(checkpoint=checkpoint)
        with reporting.step('Verify MCU uptime grew by the elapsed host time, within 5 s'):
            continuous_uptime(before.seconds, after, time.monotonic() - before.clock)
