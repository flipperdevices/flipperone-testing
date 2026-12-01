"""Firmware selection and write verification for the Hermes hardware job."""

import hashlib
import importlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from fone_testing.runtime.errors import Failure


REVISION = '0123456789abcdef0123456789abcdef01234567'
PASSWORD = 'example-dut-password'
IMAGE = b'converted MCU image'


@pytest.fixture
def tool(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / 'tools'))
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({
        'lease': 'hw-lease',
        'duts': [{'name': 'dut0', 'place': 'fone02', 'network': {'password': PASSWORD}}],
    }))
    monkeypatch.setenv('FO_LEASE', str(lease))
    return importlib.import_module('prepare_hermes_mcu')


@pytest.mark.parametrize('revision', ['', REVISION])
@pytest.mark.parametrize('readback_matches', [True, False])
def test_prepares_only_the_selected_mcu(tool, monkeypatch, tmp_path, revision, readback_matches):
    spec = {'format': 'uf2', 'sha256': hashlib.sha256(IMAGE).hexdigest(),
            'expect': {'rp2350_firmware_commit': REVISION[:8], 'rp2350_firmware_target': '2'}}

    def download(selected, directory, *, open_url):
        assert selected['revision'] == REVISION
        (directory / 'mcu-swd.uf2').write_bytes(IMAGE)
        return spec

    def nightly(argv):
        assert not revision
        assert argv[:4] == ['--channel', 'nightly', '--mcu-only', '--download']
        directory = Path(argv[-1])
        tool.candidates.write_json(directory / 'candidate.json', {
            'schema': 1, 'hardware': 'flipper-one', 'mcu': download({'revision': REVISION}, directory, open_url=None),
        })
        tool.candidates.write_json(directory / 'provenance.json', {
            'mcu': {'revision': REVISION}, 'build': {'number': 42},
        })
        return 0

    def explicit(client, requested):
        assert requested == revision == REVISION
        return {'revision': requested}

    monkeypatch.setattr(tool.candidates, 'main', nightly)
    monkeypatch.setattr(tool.mcu, 'resolve_revision', explicit)
    monkeypatch.setattr(tool.mcu, 'validate_metadata', lambda selected, requested: None)
    monkeypatch.setattr(tool.mcu, 'download_image', download)

    calls = []

    def run(command, **kwargs):
        calls.append(command[1])
        if command[1] == 'upload':
            assert Path(command[2]).read_bytes() == IMAGE
            return subprocess.CompletedProcess(command, 0)
        assert command[1:4] == ['prepare', 'dut0', '--manifest']
        assert command[5:] == ['--state', 'linux']
        manifest = json.loads(Path(command[4]).read_text())
        assert manifest == {'schema': 1, 'hardware': 'flipper-one', 'mcu': spec}
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            'ok': True, 'lease': {'password': PASSWORD},
            'report': {'ok': True, 'state': 'linux', 'manifest': manifest,
                       'steps': [{'name': 'flash-mcu', 'result': {'verified': True, 'sha256': spec['sha256']}}],
                       'versions': {'mcu': {**spec['expect'],
                                            'rp2350_firmware_commit': REVISION[:8] if readback_matches else 'wrong'}},
                       'diagnostic': f'Contains the known secret {PASSWORD}'},
        }))

    monkeypatch.setattr(tool.subprocess, 'run', run)
    summary = tmp_path / 'summary'
    output = tmp_path / 'artifacts'
    if readback_matches:
        tool.prepare(revision, output, summary)
        assert REVISION in summary.read_text()
        assert ('Explicit published revision' if revision else 'Nightly build `42`') in summary.read_text()
    else:
        with pytest.raises(Failure, match='does not match the selected dev identity'):
            tool.prepare(revision, output, summary)
        assert not summary.exists()
    assert calls == ['upload', 'prepare']
    assert PASSWORD not in (output / 'prepared.json').read_text()
    assert not (output / 'mcu-swd.uf2').exists()


def test_refuses_to_select_or_write_for_another_place(tool, monkeypatch, tmp_path):
    lease = tmp_path / 'lease.json'
    lease.write_text('{"lease":"wrong","duts":[{"place":"fone01"}]}')
    monkeypatch.setattr(tool, 'select', lambda *args: pytest.fail('must verify the lease before selecting firmware'))
    with pytest.raises(tool.RunError, match='single fone02 lease'):
        tool.prepare('', tmp_path / 'artifacts', tmp_path / 'summary')
