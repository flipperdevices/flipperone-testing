"""Load the standalone agent and provide deterministic command output."""
import importlib.util
from fone_testing.runtime.paths import AGENTS_ROOT

spec = importlib.util.spec_from_file_location("test_workload_agent", AGENTS_ROOT / "workloads.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

MEMTESTER_OUTPUT = """memtester version 4.7.1 (64-bit)
got  16MB (16777216 bytes), trying mlock ...locked.
Loop 1/1:
  Stuck Address       : ok
  Random Value        : ok
  Compare XOR         : ok
  Compare SUB         : ok
  Compare MUL         : ok
  Compare DIV         : ok
  Compare OR          : ok
  Compare AND         : ok
  Sequential Increment: ok
  Solid Bits          : testing 0\b\b\b\b\b\b\b\b\bok
  Block Sequential    : ok
  Checkerboard        : ok
  Bit Spread          : ok
  Bit Flip            : ok
  Walking Ones        : ok
  Walking Zeroes      : ok
  8-bit Writes        : ok
  16-bit Writes       : ok

Done.
"""
