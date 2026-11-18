"""Shared-action materialization preserves pinned sources and isolates caller files."""
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('materialize_source', Path(__file__).parents[3] / 'tools/materialize_source.py')
source_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(source_tool)


def test_materialize_replaces_stale_sources_and_preserves_the_caller(tmp_path):
    source, workspace = tmp_path / 'archive', tmp_path / 'workspace'
    source.mkdir()
    (source / 'pyproject.toml').write_text('pinned')
    (source / '.github/actions').mkdir(parents=True)
    (source / '.github/actions/action.yml').write_text('shared')
    (source / '.git').mkdir()
    (source / '.git/config').write_text('never copy credentials')
    workspace.mkdir()
    (workspace / 'firmware').write_text('caller')
    target = source_tool.materialize(source, workspace, 'owner/repo', 'a'*40)
    assert (target / '.github/actions/action.yml').read_text() == 'shared'
    assert not (target / '.git').exists()
    assert json.loads((target / 'system-testing-source.json').read_text())['revision'] == 'a'*40
    (target / 'stale.py').write_text('stale')
    source_tool.materialize(source, workspace, 'owner/repo', 'b'*40)
    assert not (target / 'stale.py').exists()
    assert (workspace / 'firmware').read_text() == 'caller'


def test_materialize_rejects_symlink_destination_and_source_overlap(tmp_path):
    source, workspace = tmp_path / 'archive', tmp_path / 'workspace'
    source.mkdir()
    workspace.mkdir()
    (workspace / 'system-testing').symlink_to(source)
    with pytest.raises(ValueError, match='Unsafe'):
        source_tool.materialize(source, workspace, 'owner/repo', 'a'*40)
    with pytest.raises(ValueError, match='Unsafe'):
        source_tool.materialize(source, source, 'owner/repo', 'a'*40)
