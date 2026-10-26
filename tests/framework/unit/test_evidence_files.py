"""Portable evidence reads retain file bounds and replacement checks."""
import os

import pytest

from fone_testing.reporting.evidence.files import open_readonly
from fone_testing.reporting.evidence.sanitize import read_file


def test_regular_file_is_read_without_a_platform_nofollow_flag(tmp_path, monkeypatch):
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    path = tmp_path / 'evidence.txt'
    path.write_bytes(b'selected evidence')
    assert read_file(path) == b'selected evidence'


def test_replaced_file_is_rejected_before_any_content_is_read(tmp_path, monkeypatch):
    path, replacement = tmp_path / 'evidence.txt', tmp_path / 'replacement.txt'
    path.write_bytes(b'original')
    replacement.write_bytes(b'unselected evidence')
    original_open = os.open
    monkeypatch.delattr(os, 'O_NOFOLLOW', raising=False)
    def replace_before_open(filename, flags):
        replacement.replace(path)
        return original_open(filename, flags)
    monkeypatch.setattr(os, 'open', replace_before_open)
    with pytest.raises(OSError, match='changed while opening'):
        open_readonly(path)
