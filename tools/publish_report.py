"""Source-checkout CLI for fo_testing.reporting.allure.publication."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    runpy.run_module("fo_testing.reporting.allure.publication", run_name="__main__")
