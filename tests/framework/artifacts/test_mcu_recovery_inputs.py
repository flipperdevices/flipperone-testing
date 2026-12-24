"""Nightly recovery consumes the selected publication and the same prepared DUT."""
import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.errors import Failure
from tests.e2e.mcu_recovery.session import inputs
from tools import prepare_mcu_recovery as recovery


@pytest.fixture
def nightly(tmp_path, monkeypatch):
    revision = 'a' * 40
    base = f'https://example.test/mcu={revision}__ref=dev/'
    url = base + 'manifest.json'
    images = {'f2/flipperone-mcu-firmware.bin': b'normal', 'f2/flipperone-mcu-recovery.uf2': b'recovery'}
    manifest = json.dumps({'files': [
        dict(path=path, size=len(data), sha256=hashlib.sha256(data).hexdigest())
        for path, data in images.items()]}).encode()
    urls = {base + path: data for path, data in images.items()}
    urls[url] = manifest
    urls[f'https://raw.githubusercontent.com/flipperdevices/flipperone-mcu-firmware/{revision}/scripts/updater.py'] = b'updater'
    urls[recovery.PERIPHERY] = b'wheel'
    monkeypatch.setattr(recovery, 'PERIPHERY_SHA256', hashlib.sha256(b'wheel').hexdigest())
    monkeypatch.setattr(recovery.candidates, 'request', lambda url: io.BytesIO(urls[url]))

    provenance = dict(mcu=dict(revision=revision, manifest_url=url),
                      metadata_sha256={url: hashlib.sha256(manifest).hexdigest()})
    linux = dict(BUILD_ID='123', kernel='test', profile='desktop')
    mcu = dict(rp2350_firmware_commit='aaaaaaa', rp2350_firmware_commit_dirty='false', rp2350_firmware_target='2')
    candidate = dict(linux=dict(expect=linux, sha256='linux'), mcu=dict(expect=mcu, sha256='mcu'))
    monkeypatch.setattr(recovery.candidates, 'load_selection', lambda _: (candidate, provenance))
    dut = dict(name='dut0', state='linux', uarts=dict.fromkeys(('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli')),
               usb={'dut': {}, 'probe': {}}, network=dict(username='user', address='192.0.2.1'))
    monkeypatch.setattr(recovery, 'read_lease', lambda: dict(lease='current', duts=[dut]))
    client = Mock()
    client.identity.return_value.as_dict.return_value = dict(linux)
    client.shell.run.return_value.stdout = b'Welcome to Linux\nfa2eefae-cb20-4a80-aa2d-430db41dcda8\n'
    monkeypatch.setattr(recovery, 'Linux', lambda resources: client)
    for stage in ('system', 'units'):
        write_json(tmp_path / stage / 'summary.json', dict(profile='qualification-mcu-' + stage, handover_ready=True,
                   phases=[dict(name='mcu-runtime', status='failed')]))
    units = tmp_path / 'units'
    write_json(units / 'lease-summary.json', {'lease': 'current'})
    write_json(units / 'initial.json', {})
    steps = [dict(name='flash-' + part, result=dict(verified=True, sha256=part)) for part in ('linux', 'mcu')]
    report = dict(ok=True, manifest=candidate, state='linux', steps=steps,
                  versions=dict(linux=linux, mcu=dict(mcu, rp2350_firmware_version='dev-test')))
    write_json(units / 'prepared.json', dict(ok=True, report=report))
    return urls, client


def test_recovery_after_product_failure_uses_pinned_images_and_current_root(nightly, tmp_path):
    output = tmp_path / 'recovery'
    recovery.prepare(tmp_path, tmp_path, output)
    selected = inputs(output / 'inputs.json')
    assert selected['expect']['rp2350_firmware_version'] == 'dev-test'
    assert selected['linux']['root_uuid'] == 'fa2eefae-cb20-4a80-aa2d-430db41dcda8'
    assert {name: item['path'].read_bytes() for name, item in selected['files'].items()} == {
        'recovery': b'recovery', 'normal': b'normal', 'updater': b'updater', 'periphery': b'wheel'}


@pytest.mark.parametrize('suffix', ['manifest.json', 'recovery.uf2', 'firmware.bin', '.whl'])
def test_publication_drift_blocks_recovery(nightly, tmp_path, suffix):
    urls, client = nightly
    url = next(url for url in urls if url.endswith(suffix))
    urls[url] = urls[url] + b' ' if suffix == 'manifest.json' else b'x' * len(urls[url])
    with pytest.raises(Failure, match='publication changed|checksum mismatch'):
        recovery.prepare(tmp_path, tmp_path, tmp_path / 'recovery')
    client.shell.run.assert_not_called()
    assert not (tmp_path / 'recovery/inputs.json').exists()


@pytest.mark.parametrize('stage', ['system', 'units'])
@pytest.mark.parametrize('handover', [{}, {'handover_ready': False}])
def test_missing_or_unsafe_handover_blocks_recovery(nightly, tmp_path, stage, handover):
    write_json(tmp_path / stage / 'summary.json', dict(profile='qualification-mcu-' + stage,
               finished_at=1, **handover))
    with pytest.raises(Failure, match='Unsafe MCU recovery handover'):
        recovery.prepare(tmp_path, tmp_path, tmp_path / 'recovery')
    assert not (tmp_path / 'recovery').exists()


@pytest.mark.parametrize('output', [b'', b'Welcome to Linux\n', b'Welcome to Linux\n\n'])
def test_missing_root_uuid_blocks_recovery(nightly, tmp_path, output):
    _, client = nightly
    client.shell.run.return_value.stdout = output
    with pytest.raises(Failure, match='root_uuid'):
        recovery.prepare(tmp_path, tmp_path, tmp_path / 'recovery')
    assert not (tmp_path / 'recovery/inputs.json').exists()


def test_recovery_refuses_a_different_lease(nightly, tmp_path):
    write_json(tmp_path / 'units/lease-summary.json', {'lease': 'other'})
    with pytest.raises(Failure, match='different or unknown lease'):
        recovery.prepare(tmp_path, tmp_path, tmp_path / 'recovery')
    assert not (tmp_path / 'recovery').exists()


def test_wrong_live_linux_blocks_recovery(nightly, tmp_path):
    _, client = nightly
    client.identity.return_value.as_dict.return_value['BUILD_ID'] = 'another'
    with pytest.raises(Failure, match='BUILD_ID'):
        recovery.prepare(tmp_path, tmp_path, tmp_path / 'recovery')
    assert not (tmp_path / 'recovery/inputs.json').exists()
