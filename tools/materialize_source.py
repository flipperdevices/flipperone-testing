"""Materialize the organization-shared action archive without a checkout token."""
import json
import os
from pathlib import Path
import shutil
import tempfile


def materialize(source, workspace, repository, revision):
    source, workspace = source.resolve(), workspace.resolve()
    target = workspace / 'system-testing'
    if (workspace == source or source in workspace.parents or target.is_symlink()
            or target.resolve() in (source, *source.parents)):
        raise ValueError('Unsafe system-testing destination')
    workspace.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.system-testing-', dir=workspace))
    try:
        shutil.copytree(source, staging, dirs_exist_ok=True, symlinks=True,
                        ignore=shutil.ignore_patterns('.git', '.venv*', '__pycache__',
                            '.pytest_cache', 'node_modules', 'test-results'))
        (staging / 'system-testing-source.json').write_text(json.dumps({
            'repository': repository, 'revision': revision}, indent=2) + '\n')
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target


if __name__ == '__main__':
    materialize(Path(__file__).resolve().parents[1], Path(os.environ['GITHUB_WORKSPACE']),
                os.environ['SOURCE_REPOSITORY'], os.environ['SOURCE_REF'])
