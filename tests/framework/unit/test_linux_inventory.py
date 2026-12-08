"""Collect real sysfs-shaped fixtures; missing data must not become healthy defaults."""
from pathlib import Path

import pytest

from fone_testing.platforms.linux.remote import inventory
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from tests.product.compute import test_initialization as compute
from tests.product.firmware import test_initialization as firmware
from tests.product.power import test_initialization as power
from tests.product.system import test_initialization as usb


def put(root, path, value):
    target = root / path.lstrip('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value)
    return target


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    # Redirect only the collector's filesystem entry points, not its read/parse logic.
    monkeypatch.setattr(inventory, 'Path', lambda path: tmp_path / str(path).lstrip('/'))
    monkeypatch.setattr(inventory, 'command', lambda argv: {
        'returncode': 0, 'stdout': '[]' if argv[0] == 'ip' else 'running', 'stderr': ''})
    return tmp_path


@pytest.fixture
def reporting():
    # The product checks report steps; use the real facade with native output disabled.
    return Reporting(Sanitizer(), enabled=False)


def test_missing_sysfs_trees_stay_missing(sysfs, reporting):
    observed = inventory.collect()
    for field in ('usb', 'typec', 'cpufreq', 'thermal', 'mcu_functions', 'power_supply', 'rtc'):
        assert observed[field] == []
    assert observed['ufs_health'] is None and observed['cpu_online'] is None
    with pytest.raises(AssertionError, match='missing'):
        usb.TestUsbInitialization().test_onboard_usb_device_link(
            observed, '2-1.1', '0e8d:7961', 'usb', 5000, reporting)


@pytest.mark.parametrize('raw', ['', 'unavailable', '42.5'])
def test_malformed_thermal_reading_cannot_pass(sysfs, reporting, raw):
    put(sysfs, '/sys/class/thermal/thermal_zone0/type', 'package-thermal')
    put(sysfs, '/sys/class/thermal/thermal_zone0/temp', raw)
    observed = inventory.collect()
    assert observed['thermal'][0]['temp'] is None
    with pytest.raises(AssertionError):
        compute.TestProcessorInitialization().test_thermal_zone_initialized(observed, 'package-thermal', reporting)


def test_unreadable_attribute_does_not_hide_other_devices(sysfs, monkeypatch):
    blocked = put(sysfs, '/sys/class/thermal/thermal_zone0/temp', '42000')
    put(sysfs, '/sys/class/thermal/thermal_zone0/type', 'package-thermal')
    put(sysfs, '/sys/class/power_supply/bq28z620-0/type', 'Battery')
    read_text = Path.read_text

    def read(path, *args, **kwargs):
        if path == blocked:
            raise PermissionError('synthetic sysfs permission failure')
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read)
    observed = inventory.collect()
    assert observed['thermal'][0]['temp'] is None
    assert observed['power_supply'][0]['type'] == 'Battery'
    assert observed['power_supply'][0]['voltage_now'] is None


def test_invalid_cpufreq_and_missing_rtc_epoch_are_not_defaulted(sysfs, reporting):
    policy = '/sys/devices/system/cpu/cpufreq/policy0/'
    put(sysfs, policy + 'related_cpus', '0 1 2 3')
    put(sysfs, policy + 'scaling_driver', 'cpufreq-dt')
    put(sysfs, policy + 'cpuinfo_max_freq', 'not-a-frequency')
    put(sysfs, '/sys/class/rtc/rtc0/date', '2026-10-31')
    observed = inventory.collect()
    assert observed['cpufreq'][0]['max_khz'] is None
    assert observed['rtc'][0]['since_epoch'] is None
    with pytest.raises(AssertionError, match='maximum None'):
        compute.TestProcessorInitialization().test_cpu_frequency_policy(
            observed, 'policy0', '0 1 2 3', 2016000, reporting)


def test_unbound_mcu_typec_cell_remains_a_failure(sysfs, reporting):
    client = '/sys/bus/i2c/devices/0-0069/'
    put(sysfs, client + 'of_node/compatible', 'flipper,one-mcu\0')
    (sysfs / (client + 'flipper-one-typec.0.auto').lstrip('/')).mkdir()
    observed = inventory.collect()
    assert observed['mcu_functions'] == [{'name': 'flipper-one-typec', 'driver': None}]
    with pytest.raises(firmware.UcsiDriverMissing, match='no bound driver'):
        firmware.TestFirmwareInitialization().test_mcu_function_initialized(
            observed, 'flipper-one-typec', 'flipper-one-typec', reporting)


@pytest.mark.parametrize('speed,bound', [('480', True), ('5000', False)])
def test_slow_or_unbound_usb_device_cannot_pass(sysfs, reporting, speed, bound):
    device = '/sys/bus/usb/devices/2-1.1/'
    put(sysfs, device + 'idVendor', '0e8d')
    put(sysfs, device + 'idProduct', '7961')
    put(sysfs, device + 'speed', speed)
    if bound:
        driver = sysfs / 'sys/bus/usb/drivers/usb'
        driver.mkdir(parents=True)
        (sysfs / (device + 'driver').lstrip('/')).symlink_to(driver, target_is_directory=True)
    observed = inventory.collect()
    assert observed['usb'][0]['speed'] == speed
    assert observed['usb'][0]['driver'] == ('usb' if bound else None)
    with pytest.raises(AssertionError):
        usb.TestUsbInitialization().test_onboard_usb_device_link(
            observed, '2-1.1', '0e8d:7961', 'usb', 5000, reporting)


@pytest.mark.parametrize('field', ['voltage_now', 'temp'])
@pytest.mark.parametrize('raw', [None, '', 'unavailable', '42.5'])
def test_missing_or_invalid_battery_reading_is_a_descriptive_failure(sysfs, reporting, field, raw):
    supply = '/sys/class/power_supply/bq28z620-0/'
    values = {'present': '1', 'health': 'Good', 'voltage_now': '8587000', 'temp': '275'}
    values[field] = raw
    for attribute, value in values.items():
        if value is not None:
            put(sysfs, supply + attribute, value)
    observed = inventory.collect()
    assert observed['power_supply'][0][field] == raw
    with pytest.raises(AssertionError, match=rf'bq28z620-0.*{field}.*{raw!r}'):
        power.TestPowerInitialization().test_battery_reports_healthy_state(observed, reporting)


@pytest.mark.parametrize('raw', [None, '', 'unavailable', 'NaN', 'inf', '-inf'])
def test_missing_or_invalid_usb_speed_is_a_descriptive_failure(sysfs, reporting, raw):
    device = '/sys/bus/usb/devices/2-1.1/'
    put(sysfs, device + 'idVendor', '0e8d')
    put(sysfs, device + 'idProduct', '7961')
    if raw is not None:
        put(sysfs, device + 'speed', raw)
    driver = sysfs / 'sys/bus/usb/drivers/usb'
    driver.mkdir(parents=True)
    (sysfs / (device + 'driver').lstrip('/')).symlink_to(driver, target_is_directory=True)
    observed = inventory.collect()
    assert observed['usb'][0]['speed'] == raw
    with pytest.raises(AssertionError, match=rf'2-1\.1.*speed.*{raw!r}'):
        usb.TestUsbInitialization().test_onboard_usb_device_link(
            observed, '2-1.1', '0e8d:7961', 'usb', 5000, reporting)


def test_incomplete_ufs_health_descriptors_stay_incomplete(sysfs):
    controller = '/sys/bus/platform/devices/ufshc/'
    put(sysfs, controller + 'of_node/compatible', 'rockchip,rk3576-ufshc\0')
    put(sysfs, controller + 'health_descriptor/eol_info', '0x02')
    put(sysfs, controller + 'geometry_descriptor/raw_device_capacity', 'invalid-hex')
    health = inventory.collect()['ufs_health']
    assert health['manufacturer'] is None and health['product'] is None
    assert health['life_time_estimation_a'] is None
    assert health['raw_device_capacity'] == 'invalid-hex'
    assert health['pre_eol_info'] == '0x02'
