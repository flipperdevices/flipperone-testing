"""Source-checkout CLI for fone_testing.execution.workflow_start."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    runpy.run_module("fone_testing.execution.workflow_start", run_name="__main__")
