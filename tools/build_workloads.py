"""Source-checkout CLI for fone_testing.infrastructure.builds.workloads."""
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    if not any(value.split('=', 1)[0] == '--selftest-spec' for value in sys.argv[1:]):
        sys.argv += ['--selftest-spec', str(Path(__file__).resolve().parents[1] / 'tests/product/compute/selftests.json')]
    runpy.run_module("fone_testing.infrastructure.builds.workloads", run_name="__main__")
