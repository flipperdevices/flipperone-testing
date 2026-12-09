"""Decode complete and partial MCU CLI replies without choosing product criteria."""

import pytest

from fone_testing.platforms.mcu import power_response as mcu_power
from fone_testing.platforms.mcu import compute_response as mcu_compute
from fone_testing.platforms.mcu import boot_response as mcu_boot
from tests.framework.fakes.mcu import REPLIES, uptime_reply
from fone_testing.platforms.mcu import firmware_response as mcu_firmware


UNITS = ('test_test_basic()\r\n..cb_overwrite_true_basic()\r\n.nvm_int32_set_get()\r\n'
         '.clay_duplicate_id_reports_details()\r\n...Consumed: 123 ms\r\nStatus: \x1b[32mPASSED\x1b[0m\r\n')
POWER = ('state : charged\nBAT.level : 95%\nBAT.voltage : 8100 mV\nBAT.NTC : 30.5C\n'
         'USB.voltage : 5000 mV\ncharger.temperature : 35.0C\ncharger.enabled : 1\n')
# Recorded from `power info` with Linux running: the shared power ICs answered some reads.
POWER_ABSENT = ('state : charging\nBAT.level : 55%\nBAT.voltage : 7694 mV\nBAT.NTC : n/a\n'
                'USB.voltage : 4962 mV\ncharger.temperature : n/a\ncharger.enabled : n/a\n')
HEAP = 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n'


def test_finite_runtime_outputs_are_parsed_without_invented_passes():
    assert mcu_compute.heap(HEAP)['Free heap size'] == 1000
    assert mcu_power.power(POWER)['state'] == 'charged'
    assert mcu_boot.uptime('uptime\nUptime: 2h3m4s\ncontrol>: \n') == 7384
    assert mcu_boot.desktop('running app: cpu_app_start\n')['running_app'] == 'cpu_app_start'
    assert mcu_boot.desktop('running app: cpu_app_maskrom\n')['running_app'] == 'cpu_app_maskrom'
    assert mcu_boot.desktop('no app is running\n')['running_app'] is None
    assert len(mcu_firmware.unit_tests(UNITS)['executed_cases']) == 4
    assert mcu_firmware.unit_tests(UNITS.replace('PASSED', 'FAILED'))['status'] == 'failed'
    assert mcu_firmware.apps('Available apps:\ncontrol>: \n') == {}
    assert mcu_firmware.log('dmesg\ncontrol>: \n')['levels'] == dict.fromkeys('EWIDT', 0)
    assert mcu_compute.threads('Threads: 0, ISR Time: 0.00%, Uptime: 0h0m0s\n')['threads'] == []


def test_a_reading_the_device_did_not_take_is_absent_not_invalid():
    value = mcu_power.power(POWER_ABSENT)
    assert mcu_power.measured(value, 'BAT.voltage') == 7694
    assert mcu_power.measured(value, 'BAT.NTC') is None
    assert mcu_power.measured(value, 'charger.temperature') is None
    # Firmware before the absent-value support named the state it could not determine.
    assert mcu_power.power(POWER_ABSENT.replace('charging', 'unknown'))['state'] == 'unknown'


@pytest.mark.parametrize('parser,text', [
    (mcu_compute.heap, HEAP + 'Free heap size: 1000\n'),
    (mcu_power.power, POWER.replace('charger.enabled : 1', 'charger.enabled : 165')),
    (mcu_power.power, POWER.replace('charger.enabled : 1\n', '')),
    (mcu_power.power, POWER.replace('5000 mV', '5000C')), (mcu_power.power, POWER.replace('30.5C', 'nanC')),
    (mcu_power.power, POWER.replace('95%', '95')), (mcu_power.power, POWER.replace('30.5C', 'N/A')),
    (mcu_boot.uptime, 'Uptime: 0h60m0s'), (mcu_boot.uptime, 'help'),
    (mcu_boot.desktop, 'no app is running\nrunning app: cpu_app_start'),
    (mcu_firmware.unit_tests, UNITS.replace('Status:', 'Interrupted:')),
    (mcu_firmware.unit_tests, UNITS.replace('Consumed: 123 ms', 'Timeout')),
])
def test_bad_or_partial_mcu_output_cannot_pass(parser, text):
    with pytest.raises(ValueError):
        parser(text)


def test_mcu_diagnostics_follow_the_firmware_formats():
    threads = mcu_compute.threads('\x1b[2J' + REPLIES['top 0'] + '\x1b[0J')['threads']
    assert [(row['thread'], row['state'], row['stack_min_free']) for row in threads] == [
        ('cli_uart Cli Uart Shell', 'Running', 2048), ('IDLE', 'Ready', 256)]
    log = mcu_firmware.log('dmesg\r\n120 \x1b[31m[E][Pd] \x1b[0mtimeout\r\n' + REPLIES['dmesg'])
    assert log['levels']['E'] == 1 and log['errors'] == ['[Pd] timeout'] and log['warnings']
    assert mcu_firmware.i2c_devices(REPLIES['i2c search main'], 'main') == ['0x20', '0x22', '0x45', '0x47', '0x55', '0x6b']
    assert set(mcu_firmware.apps(REPLIES['desktop list_apps'])) == {'cpu_app_start', 'cpu_app_maskrom'}
    assert mcu_firmware.verdict(REPLIES['hmi_test haptic 47 300']) == {'status': 0}
    assert mcu_firmware.verdict('Haptic playback failed\r\nRET: 1\r\n') == {'status': 1}


@pytest.mark.parametrize('parser,text', [
    (mcu_compute.threads, REPLIES['top 0'].replace('Threads: 2', 'Threads: 3')),
    (mcu_compute.threads, 'top 0\r\n'),
    (mcu_firmware.log, 'invalid log row\r\n'),
    (lambda text: mcu_firmware.i2c_devices(text, 'main'), REPLIES['i2c search main'].rsplit('70 |', 1)[0]),
    (lambda text: mcu_firmware.i2c_devices(text, 'control'), REPLIES['i2c search main']),
    (mcu_firmware.apps, REPLIES['desktop list_apps'].replace('Available apps:', '')),
    (mcu_firmware.apps, 'Available apps:\ninvalid app row\n'),
    (mcu_firmware.verdict, 'Haptic effect played.\r\n'),
])
def test_partial_mcu_diagnostics_cannot_pass(parser, text):
    with pytest.raises(ValueError):
        parser(text)
