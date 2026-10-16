"""MCU results must fail closed on incomplete CLI output or unsafe images."""
import hashlib
import io
from pathlib import Path
import struct

import pytest

from nightly import mcu, mcu_image as image
from nightly.run import Failure, Suite, check_mcu_prepare
from types import SimpleNamespace
from unittest.mock import patch


UNITS = ('test_test_basic()\r\n..cb_overwrite_true_basic()\r\n.nvm_int32_set_get()\r\n'
         '.clay_duplicate_id_reports_details()\r\n...Consumed: 123 ms\r\nStatus: \x1b[32mPASSED\x1b[0m\r\n')
POWER = ('state : charged\nBAT.level : 95%\nBAT.voltage : 8100 mV\nBAT.NTC : 30.5C\n'
         'USB.voltage : 5000 mV\ncharger.temperature : 35.0C\ncharger.enabled : 1\n')
HEAP = 'Free heap size: 1000\nTotal heap size: 2000\nMinimum heap size: 900\nMaximum heap block: 500\n'


def test_finite_runtime_outputs_are_parsed_without_invented_passes():
    assert mcu.heap(HEAP)['Free heap size'] == 1000
    assert mcu.power(POWER)['state'] == 'charged'
    assert mcu.uptime('uptime\nUptime: 2h3m4s\ncontrol>: \n') == 7384
    assert mcu.desktop('running app: cpu_app_start\n')['running_app'] == 'cpu_app_start'
    assert mcu.desktop('running app: cpu_app_maskrom\n')['running_app'] == 'cpu_app_maskrom'
    assert len(mcu.unit_tests(UNITS)['executed_cases']) == 4
    mcu.continuous_uptime(10, 610, 601)


@pytest.mark.parametrize('parser,text', [
    (mcu.heap, HEAP.replace('900', '0')), (mcu.heap, HEAP.replace('500', '1500')),
    (mcu.heap, HEAP + 'Free heap size: 1000\n'),
    (mcu.power, POWER.replace('95%', '101%')), (mcu.power, POWER.replace('8100 mV', '0 mV')),
    (mcu.power, POWER.replace('charger.enabled : 1', 'charger.enabled : 165')),
    (mcu.power, POWER.replace('charger.enabled : 1\n', '')),
    (mcu.power, POWER.replace('5000 mV', '5000C')), (mcu.power, POWER.replace('30.5C', 'nanC')),
    (mcu.uptime, 'Uptime: 0h60m0s'), (mcu.uptime, 'help'),
    (mcu.desktop, 'no app is running'), (mcu.desktop, 'running app: self_check'),
    (mcu.unit_tests, UNITS.replace('PASSED', 'FAILED')),
    (mcu.unit_tests, UNITS.replace('Status:', 'Interrupted:')),
    (mcu.unit_tests, UNITS.replace('nvm_int32_set_get()', 'missing()')),
    (mcu.unit_tests, UNITS + 'Leaked: 128\n'),
    (mcu.unit_tests, UNITS.replace('Consumed: 123 ms', 'Timeout')),
])
def test_bad_or_partial_mcu_output_cannot_pass(parser, text):
    with pytest.raises(ValueError):
        parser(text)


def test_uptime_catches_a_reset_even_when_new_uptime_exceeds_the_baseline():
    with pytest.raises(ValueError, match='discontinuity'):
        mcu.continuous_uptime(10, 70, 600)


def test_mcu_firmware_failed_status_is_a_test_assertion(tmp_path):
    suite = Suite(SimpleNamespace(output=tmp_path, started_at=None, timeout_seconds=60))
    response = SimpleNamespace(stdout=UNITS.replace('PASSED', 'FAILED').encode())
    with patch.object(suite, 'command', return_value=response), pytest.raises(AssertionError, match='explicitly pass'):
        suite.mcu_check('unit_tests', mcu.unit_tests)


def test_identity_requires_exact_fields_and_original_hardware_uid():
    expected = {'rp2350_firmware_commit': '12345678', 'rp2350_firmware_commit_dirty': 'false',
                'rp2350_firmware_target': '2'}
    text = ''.join(k + ': ' + v + '\n' for k, v in expected.items()) + 'rp2350_hardware_uid: 1234567890abcdef\n'
    assert mcu.identity(text, expected, '1234567890abcdef')
    for bad in (text.replace('false', 'true'), text.replace('12345678\n', '12345679\n'),
                text.replace('2\n', '1\n'), text.replace('1234567890abcdef', 'aaaaaaaaaaaaaaaa')):
        with pytest.raises(ValueError):
            mcu.identity(bad, expected, '1234567890abcdef')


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


@pytest.fixture
def uf2(monkeypatch):
    table = image.uf2_block(image.BASE, bytes(range(256)), 0, 1)
    digest = hashlib.sha256(table).hexdigest()
    monkeypatch.setattr(image, 'TABLE_SHA256', digest)
    monkeypatch.setattr(mcu, 'TABLE_SHA256', digest)
    return image.uf2_block(image.BASE, bytes(range(256)), 0, 1, family=0xe48bff59), table


def test_addressed_image_uses_a_invalidates_b_and_preserves_nvm(uf2):
    firmware, table = uf2
    data = image.swd_image(firmware, table)
    pages = {struct.unpack_from('<I', data, i+12)[0]: data[i+32:i+288] for i in range(0,len(data),512)}
    assert pages[image.BASE] == table[32:288]
    assert pages[image.SLOT_A] == bytes(range(256))
    assert all(pages[a] == bytes([255])*256 for a in range(image.SLOT_B,image.SLOT_B+4096,256))
    assert max(pages)+256 < image.DATA_START == 0x10f02000


@pytest.mark.parametrize('bad', [b'', bytes(511), bytes(512)])
def test_invalid_firmware_never_produces_an_image(uf2, bad):
    with pytest.raises(ValueError):
        image.swd_image(bad, uf2[1])


def test_unknown_partition_table_and_nvm_overflow_fail(uf2):
    with pytest.raises(ValueError, match='unqualified'):
        image.swd_image(uf2[0], bytes(512))
    with pytest.raises(ValueError):
        image.swd_image(image.uf2_block(image.DATA_START, bytes(256), 0, 1, family=0xe48bff59), uf2[1])


def test_downloads_are_verified_before_atomic_image_publication(tmp_path, uf2):
    _, table = uf2
    firmware = image.uf2_block(image.BASE, b'\0aaaaaaa\0' + bytes(247), 0, 1, family=0xe48bff59)
    value = {'revision': 'a'*40,
             'firmware': {'url': 'firmware', 'sha256': hashlib.sha256(firmware).hexdigest(), 'size_bytes': len(firmware)},
             'partition_table': {'url':'table', 'sha256':hashlib.sha256(table).hexdigest(), 'size_bytes':len(table)}}
    data = {'firmware': firmware, 'table': table}
    open_url = lambda url: io.BytesIO(data[url])
    result = mcu.download_image(value, tmp_path, open_url=open_url)
    target = tmp_path/'mcu-swd.uf2'
    assert hashlib.sha256(target.read_bytes()).hexdigest() == result['sha256']
    assert result['expect']['rp2350_firmware_target'] == '2'
    assert result['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    before = target.read_bytes()
    data['firmware'] = firmware[:-1]
    with pytest.raises(ValueError, match='SHA-256'):
        mcu.download_image(value, tmp_path, open_url=open_url)
    assert target.read_bytes() == before


def test_runtime_commit_uses_the_exact_embedded_source_prefix_across_pages():
    data = b'x'*250 + b'\0aaaaaaa\0' + bytes(253)
    assert len(data) == 512
    blocks = b''.join(image.uf2_block(image.BASE+i*256, data[i*256:(i+1)*256], i, 2) for i in range(2))
    assert mcu.runtime_commit(blocks, 'a'*40) == 'aaaaaaa'
    with pytest.raises(ValueError, match='ambiguous'):
        mcu.runtime_commit(blocks, 'b'*40)
    payload = b'\0aaaaaaa\0aaaaaaaa\0' + bytes(238)
    with pytest.raises(ValueError, match='ambiguous'):
        mcu.runtime_commit(image.uf2_block(image.BASE, payload, 0, 1), 'a'*40)
