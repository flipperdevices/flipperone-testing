"""Run source entry points as local subprocesses."""
from pathlib import Path


def test_nightly_script_entrypoint_does_not_require_pythonpath():
    import os
    import subprocess
    import sys
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, 'tools/run_nightly.py', '--help'],
                            cwd=root, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '--candidate-dir' in result.stdout
