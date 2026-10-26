import subprocess
from types import SimpleNamespace

import pytest

import fone_testing.infrastructure.lab.tools as lab_tools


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
