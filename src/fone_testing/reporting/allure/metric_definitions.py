"""Titles and units from the schema shared with the HTML renderer."""
import json
from pathlib import Path

DEFINITIONS = json.loads((Path(__file__).parent / 'assets/metric-definitions.json').read_text(encoding='utf-8'))
METRICS = {key: tuple(value[:2]) for key, value in DEFINITIONS.items()}
