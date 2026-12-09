"""The selected kernel cases and their standalone builder input."""
import json
from pathlib import Path

SPEC = Path(__file__).with_suffix('.json')
SELFTESTS = tuple(row['binary'] for row in json.loads(SPEC.read_text()))
