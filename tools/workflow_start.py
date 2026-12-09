"""Apply the qualification set's budget to the current workflow attempt."""
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'src'), str(root)]

from fone_testing.execution.workflow_start import main
from tests.profiles.qualification import (
    QUALIFICATION_SECONDS, MIN_QUALIFICATION_SECONDS, DISPATCH_CUTOFF_SECONDS,
)

if __name__ == "__main__":
    main(window_seconds=QUALIFICATION_SECONDS, minimum_seconds=MIN_QUALIFICATION_SECONDS,
         cutoff_seconds=DISPATCH_CUTOFF_SECONDS)
