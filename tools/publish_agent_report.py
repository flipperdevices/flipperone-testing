"""Source-checkout CLI for the agent report site publisher."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    runpy.run_module("fone_testing.reporting.agent.publication", run_name="__main__")
