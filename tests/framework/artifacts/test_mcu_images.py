"""Verify pinned MCU images and conversion receipts before publishing a flashable artifact."""
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import fone_testing.infrastructure.builds.mcu as mcu
import fone_testing.infrastructure.lab.tools as lab_tools
from tests.framework.fakes.mcu_image import conversion, uf2_block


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


SPEC = importlib.util.spec_from_file_location('prepare_mcu_revision', Path(__file__).parents[3] / 'tools/prepare_mcu_revision.py')
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def test_explicit_revision_keeps_the_linux_pin_and_verifies_the_converted_mcu(tmp_path, monkeypatch, conversion):
    selected, data, _, _ = conversion
    base = tool.candidates.ARTIFACTS + 'mcu-firmware/mcu=' + selected['revision']
    selected.update(branch='dev', target='2', manifest_url=base + '/manifest.json',
                    build={'builderid': 12, 'complete': True, 'results': 0})
    selected['firmware']['url'] = base + '/f2/flipperone-mcu-firmware.uf2'
    selected['partition_table']['url'] = tool.mcu.INDEX + 'flipper-one-mcu-partition-table-dev-17112026-aaaaaaaa.uf2'
    # The converter requires the qualified table size; this fixture intentionally
    # uses a small synthetic table, so replace that metadata check only.
    original_validate = tool.mcu.validate_metadata
    def validate(value, revision):
        check = copy.deepcopy(value)
        check['partition_table']['size_bytes'] = 512
        original_validate(check, revision)
    monkeypatch.setattr(tool.mcu, 'validate_metadata', validate)
    linux = {'schema': 1, 'hardware': 'flipper-one',
             'linux': {'sha256': 'f'*64, 'expect': {'BUILD_ID': '1491', 'kernel': 'pinned', 'profile': 'Desktop'}}}
    def resolve(client, number, **kwargs):
        assert number == 149 and kwargs == {'channel': 'nightly'}
        return copy.deepcopy(linux), {'archive': {'verified_local': False}}
    monkeypatch.setattr(tool.candidates, 'resolve', resolve)
    monkeypatch.setattr(tool.mcu, 'resolve_revision', lambda client, revision: copy.deepcopy(selected))
    monkeypatch.setattr(tool.candidates, 'download_archive', lambda archive, output: (output / 'bundle.tar.zst').write_bytes(b'linux'))
    images = {selected['firmware']['url']: data['firmware'], selected['partition_table']['url']: data['table']}
    monkeypatch.setattr(tool.candidates, 'request', lambda url: io.BytesIO(images[url]))
    monkeypatch.setattr(tool.candidates, 'write_selection_summary', lambda *args, **kwargs: None)
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    tool.prepare(selected['revision'], tmp_path / 'candidate', build_number=149)
    candidate = json.loads((tmp_path / 'candidate/candidate.json').read_text())
    provenance = json.loads((tmp_path / 'candidate/provenance.json').read_text())
    assert candidate['linux'] == linux['linux']
    assert candidate['mcu']['expect']['rp2350_firmware_commit'] == 'aaaaaaa'
    assert provenance['mcu_selection'] == 'explicit-published-revision'
    assert provenance['mcu']['image']['verified_local'] is True


def test_tool_path_is_one_argument_even_with_spaces(tmp_path, monkeypatch):
    tool = tmp_path / 'offline tools.pyz'
    tool.write_bytes(b'archive')
    monkeypatch.setenv('FONE_LAB_TOOLS', str(tool))
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout='{"schema":1}', stderr='')
    monkeypatch.setattr(lab_tools.subprocess, 'run', run)
    assert lab_tools.mcu_image('--describe') == {'schema': 1}
    assert calls[0][0][1:] == [str(tool), 'mcu-image', '--describe']
    assert calls[0][1]['timeout'] == 30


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
