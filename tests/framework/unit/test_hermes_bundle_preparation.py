"""Install both verified Nightly components before the Hermes investigation."""

import importlib
import json
from pathlib import Path
import subprocess

import pytest

from fone_testing.runtime.errors import Failure


REVISION = '0123456789abcdef0123456789abcdef01234567'
PASSWORD = 'example-dut-password'


@pytest.fixture
def tool(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / 'tools'))
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({
        'lease': 'hw-lease',
        'duts': [{'name': 'dut0', 'place': 'fone02', 'network': {'password': PASSWORD}}],
    }))
    monkeypatch.setenv('FO_LEASE', str(lease))
    return importlib.import_module('prepare_hermes_bundle')


@pytest.mark.parametrize('build_number', [None, 42])
@pytest.mark.parametrize('mismatch', [None, 'linux', 'mcu'])
def test_installs_and_verifies_both_components(tool, monkeypatch, tmp_path, build_number, mismatch):
    linux = {'format': 'bundle-tar-zst', 'sha256': 'a' * 64, 'data_policy': 'reset',
             'expect': {'BUILD_ID': '1842', 'kernel': '7.4.0-test', 'profile': 'Desktop'},
             'profiles': ['Minimal', 'Desktop']}
    mcu = {'format': 'uf2', 'sha256': 'b' * 64,
           'expect': {'rp2350_firmware_commit': REVISION[:8], 'rp2350_firmware_target': '2'}}
    candidate = {'schema': 1, 'hardware': 'flipper-one', 'linux': linux, 'mcu': mcu}
    files = {'bundle.tar.zst': b'Linux archive', 'mcu-swd.uf2': b'converted MCU image'}

    def nightly(argv):
        assert argv[:5] == ['--channel', 'nightly', '--with-mcu', '--download', '--output']
        assert argv[6:] == ([] if build_number is None else ['--build-number', '42'])
        directory = Path(argv[5])
        tool.candidates.write_json(directory / 'candidate.json', candidate)
        tool.candidates.write_json(directory / 'provenance.json', {
            'bundle': {'version': 'nightly-test'}, 'mcu': {'revision': REVISION}, 'build': {'number': 42},
        })
        for name, body in files.items():
            (directory / name).write_bytes(body)
        return 0

    monkeypatch.setattr(tool.candidates, 'main', nightly)
    uploaded = []

    def run(command, **kwargs):
        if command[1] == 'upload':
            path = Path(command[2])
            assert path.read_bytes() == files[path.name]
            uploaded.append(path.name)
            return subprocess.CompletedProcess(command, 0)
        assert uploaded == ['mcu-swd.uf2', 'bundle.tar.zst']
        assert command[1:4] == ['prepare', 'dut0', '--manifest']
        assert command[5:] == ['--state', 'linux']
        assert json.loads(Path(command[4]).read_text()) == candidate
        observed_linux, observed_mcu = dict(linux['expect']), dict(mcu['expect'])
        if mismatch == 'linux':
            observed_linux['BUILD_ID'] = 'wrong'
        if mismatch == 'mcu':
            observed_mcu['rp2350_firmware_commit'] = 'wrong'
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({
            'ok': True, 'lease': {'password': PASSWORD},
            'report': {'ok': True, 'state': 'linux', 'manifest': candidate, 'steps': [
                {'name': 'flash-mcu', 'result': {'verified': True, 'sha256': mcu['sha256']}},
                {'name': 'flash-linux', 'result': {
                    'verified': True, 'sha256': linux['sha256'], 'profiles': linux['profiles'],
                }},
            ], 'versions': {'linux': observed_linux, 'mcu': observed_mcu},
                'diagnostic': f'Contains the known secret {PASSWORD}'},
        }))

    monkeypatch.setattr(tool.subprocess, 'run', run)
    summary = tmp_path / 'summary'
    output = tmp_path / 'artifacts'
    if mismatch:
        with pytest.raises(Failure):
            tool.prepare(build_number, output, summary)
        assert not summary.exists()
    else:
        tool.prepare(build_number, output, summary)
        report = summary.read_text()
        assert 'nightly-test' in report and 'build `42`' in report
        assert '1842' in report and REVISION in report
    assert PASSWORD not in (output / 'prepared.json').read_text()
    assert not any((output / name).exists() for name in files)


def test_refuses_to_select_or_write_for_another_place(tool, monkeypatch, tmp_path):
    lease = tmp_path / 'lease.json'
    lease.write_text('{"lease":"wrong","duts":[{"place":"fone01"}]}')
    monkeypatch.setattr(tool, 'select', lambda *args: pytest.fail('must verify the lease before selecting firmware'))
    with pytest.raises(tool.RunError, match='single fone02 lease'):
        tool.prepare(None, tmp_path / 'artifacts', tmp_path / 'summary')
