"""Validate MCU downloads and identify the firmware in converted images."""
import hashlib
import io
import subprocess
from types import SimpleNamespace

import pytest

from fone_testing.infrastructure.builds import mcu
from fone_testing.infrastructure.lab import tools as lab_tools


def test_runtime_commit_accepts_the_commit_folded_into_the_build_name():
    # The compiler can reuse the build name's suffix for the commit literal.
    payload = b'repetren_mcu-ui-rework-04122026-aaaaaaa\0'
    image = bytes(32) + payload.ljust(256, b'\0') + bytes(224)
    assert mcu.runtime_commit(image, 'a' * 40) == 'aaaaaaa'


@pytest.mark.parametrize('part', ['firmware', 'partition_table'])
@pytest.mark.parametrize('damage', ['truncated', 'wrong-sha256'])
def test_damaged_download_keeps_the_previous_image(tmp_path, monkeypatch, part, damage):
    data = {'firmware': b'firmware', 'partition_table': b'partition table'}
    tool = {'sha256': 'e' * 64, 'policy': {
        'partition_table_sha256': hashlib.sha256(data['partition_table']).hexdigest()}}
    selected = {'converter': tool, **{
        name: {'url': name, 'size_bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
        for name, body in data.items()}}
    body = data[part]
    data[part] = body[:-1] if damage == 'truncated' else bytes([body[0] ^ 1]) + body[1:]
    monkeypatch.setattr(mcu, 'converter', lambda: tool)
    monkeypatch.setattr(lab_tools, 'mcu_image', lambda *args: pytest.fail('Converted an unverified download'))
    target = tmp_path / 'mcu-swd.uf2'
    target.write_bytes(b'previous image')

    with pytest.raises(ValueError, match='size/SHA-256 mismatch'):
        mcu.download_image(selected, tmp_path, open_url=lambda url: io.BytesIO(data[url]))

    assert target.read_bytes() == b'previous image'
    assert list(tmp_path.iterdir()) == [target]


def test_changed_converter_is_rejected_before_download(tmp_path, monkeypatch):
    monkeypatch.setattr(mcu, 'converter', lambda: {'sha256': 'e' * 64})
    with pytest.raises(ValueError, match='saved selection'):
        mcu.download_image({'converter': {'sha256': 'f' * 64}}, tmp_path,
                           open_url=lambda _: pytest.fail('Downloaded with an unpinned converter'))


@pytest.mark.parametrize('result', [
    SimpleNamespace(returncode=1, stdout='{}', stderr='invalid UF2'),
    SimpleNamespace(returncode=0, stdout='not json', stderr=''),
    SimpleNamespace(returncode=0, stdout='[]', stderr=''),
])
def test_failed_or_invalid_converter_receipt_is_rejected(monkeypatch, result):
    monkeypatch.setattr(lab_tools.subprocess, 'run', lambda *a, **k: result)
    with pytest.raises(ValueError, match='converter'):
        lab_tools.mcu_image('--describe')


def test_converter_timeout_and_missing_archive_fail_closed(tmp_path, monkeypatch):
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired('converter', 30)
    monkeypatch.setattr(lab_tools.subprocess, 'run', timeout)
    with pytest.raises(ValueError, match='could not complete'):
        lab_tools.mcu_image('--describe')
    monkeypatch.setenv('FONE_LAB_TOOLS', str(tmp_path / 'missing.pyz'))
    with pytest.raises(ValueError, match='unavailable'):
        lab_tools.tool_sha256()
