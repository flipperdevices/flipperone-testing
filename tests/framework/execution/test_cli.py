"""The CLI entry point runs directly from a source checkout."""
import os
from pathlib import Path
import subprocess
import sys


def test_nightly_script_entrypoint_does_not_require_pythonpath():
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, 'tools/run_nightly.py', '--help'],
                            cwd=root, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '--candidate-dir' in result.stdout
