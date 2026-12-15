"""Qualification selection records and supported execution modes."""
from dataclasses import dataclass


MCU_PROFILES = frozenset(('qualification-mcu', 'qualification-mcu-system', 'qualification-mcu-units'))
RUNTIMES = ('linux', 'mcu', 'mcu-standalone')


REPORT_SUITES = {
    'qualification': 'nightly-linux',
    'qualification-linux': 'nightly-linux',
    'qualification-mcu': 'nightly-mcu',
    'qualification-mcu-system': 'nightly-mcu',
    'qualification-mcu-units': 'nightly-mcu',
}


@dataclass(frozen=True)
class Selection:
    phase: str
    tests: tuple[str, ...]
    checkpoint: str | None = None
    runtime: str | None = None
    minimum_remaining_seconds: int = 0
    optional_resources: tuple[str, ...] = ()
    stop_on_failure: bool = False
