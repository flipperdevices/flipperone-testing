"""MCU results must fail closed on incomplete CLI output or unsafe images."""
import hashlib
import io
from pathlib import Path
import struct

import pytest

import fone_testing.domains.firmware.mcu as mcu
from fone_testing.domains.power import parsers as mcu_power
from fone_testing.domains.compute import parsers as mcu_compute
from fone_testing.domains.boot import parsers as mcu_boot
from tests.product.boot.assertions import continuous_uptime
from tests.framework.fakes.mcu import REPLIES, uptime_reply
from fone_testing.domains.firmware import parsers as mcu_firmware
from fone_testing.runtime.errors import Failure
from fone_testing.execution.qualification import Suite
from fone_testing.domains.firmware.contracts import check_mcu_prepare
from types import SimpleNamespace
from unittest.mock import patch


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
    assert len(mcu_firmware.unit_tests(UNITS)['executed_cases']) == 4
    continuous_uptime(10, 610, 601)


def test_a_reading_the_device_did_not_take_is_absent_not_invalid():
    value = mcu_power.power(POWER_ABSENT)
    assert mcu_power.measured(value, 'BAT.voltage') == 7694
    assert mcu_power.measured(value, 'BAT.NTC') is None
    assert mcu_power.measured(value, 'charger.temperature') is None
    # Firmware before the absent-value support named the state it could not determine.
    assert mcu_power.power(POWER_ABSENT.replace('charging', 'unknown'))['state'] == 'unknown'


@pytest.mark.parametrize('parser,text', [
    (mcu_compute.heap, HEAP.replace('900', '0')), (mcu_compute.heap, HEAP.replace('500', '1500')),
    (mcu_compute.heap, HEAP + 'Free heap size: 1000\n'),
    (mcu_power.power, POWER.replace('95%', '101%')), (mcu_power.power, POWER.replace('8100 mV', '0 mV')),
    (mcu_power.power, POWER.replace('charger.enabled : 1', 'charger.enabled : 165')),
    (mcu_power.power, POWER.replace('charger.enabled : 1\n', '')),
    (mcu_power.power, POWER.replace('5000 mV', '5000C')), (mcu_power.power, POWER.replace('30.5C', 'nanC')),
    (mcu_power.power, POWER.replace('95%', '95')), (mcu_power.power, POWER.replace('30.5C', 'N/A')),
    (mcu_boot.uptime, 'Uptime: 0h60m0s'), (mcu_boot.uptime, 'help'),
    (mcu_boot.desktop, 'no app is running'), (mcu_boot.desktop, 'running app: self_check'),
    (mcu_firmware.unit_tests, UNITS.replace('PASSED', 'FAILED')),
    (mcu_firmware.unit_tests, UNITS.replace('Status:', 'Interrupted:')),
    (mcu_firmware.unit_tests, UNITS.replace('nvm_int32_set_get()', 'missing()')),
    (mcu_firmware.unit_tests, UNITS + 'Leaked: 128\n'),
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
    (mcu_compute.threads, REPLIES['top 0'].replace('2048', '8192')),
    (mcu_compute.threads, 'top 0\r\n'),
    (mcu_firmware.log, 'dmesg\r\n'),
    (lambda text: mcu_firmware.i2c_devices(text, 'main'), REPLIES['i2c search main'].rsplit('70 |', 1)[0]),
    (lambda text: mcu_firmware.i2c_devices(text, 'control'), REPLIES['i2c search main']),
    (mcu_firmware.apps, REPLIES['desktop list_apps'].replace('Available apps:', '')),
    (mcu_firmware.verdict, 'Haptic effect played.\r\n'),
])
def test_partial_mcu_diagnostics_cannot_pass(parser, text):
    with pytest.raises(ValueError):
        parser(text)


def test_uptime_catches_a_reset_even_when_new_uptime_exceeds_the_baseline():
    with pytest.raises(ValueError, match='discontinuity'):
        continuous_uptime(10, 70, 600)


def test_fake_mcu_clock_advances_on_a_slow_controller_and_still_exposes_resets():
    before = mcu_boot.uptime(uptime_reply(10, now=10))
    after = mcu_boot.uptime(uptime_reply(10, now=75))
    continuous_uptime(before, after, 65)
    restarted = mcu_boot.uptime(uptime_reply(75, now=75))
    with pytest.raises(ValueError, match='discontinuity'):
        continuous_uptime(before, restarted, 65)


def test_mcu_firmware_failed_status_is_a_test_assertion(tmp_path):
    suite = Suite(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=60))
    response = SimpleNamespace(stdout=UNITS.replace('PASSED', 'FAILED').encode())
    with patch.object(suite.commands, 'run', return_value=response), pytest.raises(AssertionError, match='explicitly pass'):
        suite.dut.firmware.unit_tests()


def test_identity_requires_exact_fields_and_original_hardware_uid():
    expected = {'rp2350_firmware_commit': '12345678', 'rp2350_firmware_commit_dirty': 'false',
                'rp2350_firmware_target': '2'}
    text = ''.join(k + ': ' + v + '\n' for k, v in expected.items()) + 'rp2350_hardware_uid: 1234567890abcdef\n'
    assert mcu_firmware.identity(text, expected, '1234567890abcdef')
    for bad in (text.replace('false', 'true'), text.replace('12345678\n', '12345679\n'),
                text.replace('2\n', '1\n'), text.replace('1234567890abcdef', 'aaaaaaaaaaaaaaaa')):
        with pytest.raises(ValueError):
            mcu_firmware.identity(bad, expected, '1234567890abcdef')


def test_verified_mcu_write_requires_readback_digest_and_runtime_identity():
    spec = {'sha256': 'a'*64, 'expect': {'rp2350_firmware_commit': '12345678'}}
    candidate = {'mcu': spec}
    result = {'verified': True, 'sha256': 'a'*64}
    response = {'ok': True, 'report': {'ok': True, 'manifest': candidate,
        'versions': {'mcu': spec['expect']}, 'steps': [{'name': 'flash-mcu', 'result': result}]}}
    check_mcu_prepare(candidate, response)
    result['verified'] = False
    with pytest.raises(Failure):
        check_mcu_prepare(candidate, response)
    result.update(verified=True, sha256='b'*64)
    with pytest.raises(Failure):
        check_mcu_prepare(candidate, response)


def uf2_block(payload, number=0, count=1):
    # Test input only: one absolute UF2 page, not an image converter.
    return (struct.pack('<8I', 0x0A324655, 0x9E5D5157, 0x2000, 0x10000000+number*256,
                        256, number, count, 0xe48bff59) + payload + bytes(220)
            + struct.pack('<I', 0x0AB16F30))


@pytest.fixture
def conversion(monkeypatch):
    firmware = uf2_block(b'\0aaaaaaa\0' + bytes(247))
    table = b'qualified table'
    policy = {'schema': 1, 'layout': 'qualified-f1-f2-ab', 'flash_end': '0x10f02000',
              'partition_table_sha256': hashlib.sha256(table).hexdigest()}
    tool = {'sha256': 'e'*64, 'policy': policy}
    monkeypatch.setattr(mcu.lab_tools, 'tool_sha256', lambda: tool['sha256'])
    receipt = {**policy, 'sha256': hashlib.sha256(firmware).hexdigest(),
               'bytes': len(firmware), 'firmware_sha256': hashlib.sha256(firmware).hexdigest()}
    calls = []
    def convert(*args):
        calls.append(args)
        if args == ('--describe',):
            return policy.copy()
        assert Path(args[1]).read_bytes() == firmware
        assert Path(args[3]).read_bytes() == table
        Path(args[5]).write_bytes(firmware)
        return receipt.copy()
    monkeypatch.setattr(mcu.lab_tools, 'mcu_image', convert)
    value = {'revision': 'a'*40, 'converter': tool,
             'firmware': {'url': 'firmware', 'sha256': hashlib.sha256(firmware).hexdigest(), 'size_bytes': len(firmware)},
             'partition_table': {'url': 'table', 'sha256': hashlib.sha256(table).hexdigest(), 'size_bytes': len(table)}}
    return value, {'firmware': firmware, 'table': table}, receipt, calls


def test_downloads_are_verified_before_delegation_and_atomic_publication(tmp_path, conversion):
    value, data, receipt, calls = conversion
    open_url = lambda url: io.BytesIO(data[url])
    result = mcu.download_image(value, tmp_path, open_url=open_url)
    target = tmp_path/'mcu-swd.uf2'
    assert hashlib.sha256(target.read_bytes()).hexdigest() == result['sha256']
    assert result['expect']['rp2350_firmware_target'] == '2'
    assert result['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert value['image']['converter_sha256'] == value['converter']['sha256']
    assert any(args[0] == '--firmware' for args in calls)
    before = target.read_bytes()
    calls.clear()
    data['firmware'] = data['firmware'][:-1]
    with pytest.raises(ValueError, match='SHA-256'):
        mcu.download_image(value, tmp_path, open_url=open_url)
    assert not any(args[0] == '--firmware' for args in calls)
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


def test_a_declared_commit_replaces_the_search_through_the_image(tmp_path, conversion, monkeypatch):
    # An artifact states the commit it was built from, so the image is not searched for it.
    value, data, _, _ = conversion
    monkeypatch.setattr(mcu, 'runtime_commit', lambda *args: pytest.fail('Scanned the image'))
    result = mcu.download_image(value, tmp_path, open_url=lambda url: io.BytesIO(data[url]),
                                declared_commit='aaaaaaa')
    assert result['expect']['rp2350_firmware_commit'] == 'aaaaaaa'


@pytest.mark.parametrize('field,bad', [('sha256', 'f'*64), ('firmware_sha256', 'f'*64),
    ('partition_table_sha256', 'f'*64), ('bytes', 999), ('flash_end', '0x20000000'),
    ('layout', 'unknown'), ('schema', 2)])
def test_converter_receipt_must_match_inputs_output_and_policy(tmp_path, conversion, field, bad):
    value, data, receipt, _ = conversion
    target = tmp_path/'mcu-swd.uf2'
    target.write_bytes(b'previous image')
    receipt[field] = bad
    with pytest.raises(ValueError, match='receipt mismatch'):
        mcu.download_image(value, tmp_path, open_url=lambda url: io.BytesIO(data[url]))
    assert target.read_bytes() == b'previous image'
    assert list(tmp_path.iterdir()) == [target]


def test_changed_converter_is_rejected_before_download(tmp_path, conversion):
    value, _, _, _ = conversion
    value['converter'] = {**value['converter'], 'sha256': 'f'*64}
    with pytest.raises(ValueError, match='saved selection'):
        mcu.download_image(value, tmp_path, open_url=lambda _: pytest.fail('downloaded before checking tool'))


def test_runtime_commit_uses_the_exact_embedded_source_prefix_across_pages():
    data = b'x'*250 + b'\0aaaaaaa\0' + bytes(253)
    assert len(data) == 512
    blocks = b''.join(uf2_block(data[i*256:(i+1)*256], i, 2) for i in range(2))
    assert mcu.runtime_commit(blocks, 'a'*40) == 'aaaaaaa'
    with pytest.raises(ValueError, match='ambiguous'):
        mcu.runtime_commit(blocks, 'b'*40)
    payload = b'\0aaaaaaa\0aaaaaaaa\0' + bytes(238)
    with pytest.raises(ValueError, match='ambiguous'):
        mcu.runtime_commit(uf2_block(payload), 'a'*40)
