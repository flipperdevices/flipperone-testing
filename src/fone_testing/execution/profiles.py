"""Qualification selection records, runtimes and execution budgets."""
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
MCU_QUALIFICATION_SECONDS = 45 * 60
# Reserve the functional tail: applications, HDMI, all profile boots, live user
# updates and network scenarios, after the original workload/recovery allowance.
FUNCTIONAL_BUDGET_SECONDS = 170 * 60
CPU_ADMISSION_SECONDS = 15 * 60 + 240 + FUNCTIONAL_BUDGET_SECONDS
QUALIFICATION_SECONDS = 210 * 60
MIN_QUALIFICATION_SECONDS = 200 * 60
DISPATCH_CUTOFF_SECONDS = 250 * 60


@dataclass(frozen=True)
class Selection:
    phase: str
    tests: tuple[str, ...]
    checkpoint: str | None = None
    runtime: str | None = None
    minimum_remaining_seconds: int = 0
    optional_resources: tuple[str, ...] = ()
    stop_on_failure: bool = False
