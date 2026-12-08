"""Source-checkout CLI for fone_testing.infrastructure.builds.candidates."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    runpy.run_module("fone_testing.infrastructure.builds.candidates", run_name="__main__")
