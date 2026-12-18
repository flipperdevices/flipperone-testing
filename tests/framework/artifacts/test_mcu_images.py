"""Validate MCU downloads and identify the firmware in original images."""
import hashlib
import io

import pytest

from fone_testing.infrastructure.builds import mcu


def test_runtime_commit_accepts_the_commit_folded_into_the_build_name():
    # The compiler can reuse the build name's suffix for the commit literal.
    payload = b'repetren_mcu-ui-rework-04122026-aaaaaaa\0'
    image = bytes(32) + payload.ljust(256, b'\0') + bytes(224)
    assert mcu.runtime_commit(image, 'a' * 40) == 'aaaaaaa'



def selection(data):
    return {'revision': 'a' * 40, **{
        name: {'url': name, 'size_bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
        for name, body in data.items()}}


@pytest.mark.parametrize('damage', ['truncated', 'changed'])
@pytest.mark.parametrize('part', ['firmware', 'symbols'])
def test_bad_download_preserves_previous_image(tmp_path, part, damage):
    data = {'firmware': b'firmware', 'symbols': b'\x7fELF'}
    selected = selection(data)
    body = data[part]
    data[part] = body[:-1] if damage == 'truncated' else bytes([body[0] ^ 1]) + body[1:]
    target = tmp_path / mcu.FIRMWARE_NAME
    target.write_bytes(b'previous image')
    with pytest.raises(ValueError, match='size/SHA-256 mismatch'):
        mcu.download_image(selected, tmp_path, open_url=lambda url: io.BytesIO(data[url]))
    assert target.read_bytes() == b'previous image'
    assert list(tmp_path.iterdir()) == [target]


def test_original_uf2_and_symbols_are_pinned_without_conversion(tmp_path):
    data = {'firmware': bytes(32) + b'aaaaaaa' + bytes(473), 'symbols': b'\x7fELF'}
    selected = dict(selection(data), target='2')
    spec = mcu.download_image(selected, tmp_path, open_url=lambda url: io.BytesIO(data[url]))
    assert (tmp_path / 'flipperone-mcu-firmware.uf2').read_bytes() == data['firmware']
    assert (tmp_path / 'mcu.elf').read_bytes() == data['symbols']
    assert spec['sha256'] == selected['firmware']['sha256']
    assert spec['symbols']['sha256'] == selected['symbols']['sha256']
    assert spec['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    selected['image']['sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='differs'):
        mcu.candidate_spec(selected)
