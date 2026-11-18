"""Qualification selection records, phases and workload parameters."""
from dataclasses import dataclass
import os


EXPECTED_COUNTS = {
    'tools-preflight': 1, 'install-candidate': 2, 'mcu-standalone': 12, 'mcu-runtime': 12,
    'smoke-and-tools': 61, 'cpu-stress': 1, 'memory-integrity': 1, 'ufs-file-integrity': 1,
    'ethernet-bidirectional': 2, 'wifi-connectivity': 8, 'kernel-selftests': 4,
    'post-stress-health': 61, 'planned-reboot': 63, 'mcu-after-reboot': 8,
    'functional-features': 12,
}
REQUIRED_PHASES = tuple(EXPECTED_COUNTS)
REMOVABLE_STORAGE_PHASE = 'removable-file-integrity'
PROFILE_COUNTS = {
    'qualification': EXPECTED_COUNTS,
    'qualification-linux': {
        phase: 2 if phase == 'mcu-runtime' else count
        for phase, count in EXPECTED_COUNTS.items() if phase != 'mcu-standalone'
    },
    'qualification-mcu': {
        phase: EXPECTED_COUNTS[phase] for phase in ('install-candidate', 'mcu-standalone', 'mcu-runtime')
    },
}
MCU_PROFILES = frozenset(('qualification-mcu', 'qualification-mcu-system', 'qualification-mcu-units'))
PROFILE_COUNTS['qualification-mcu-system'] = {
    **PROFILE_COUNTS['qualification-mcu'], 'mcu-runtime': PROFILE_COUNTS['qualification-mcu']['mcu-runtime'] - 1,
}
PROFILE_COUNTS['qualification-mcu-units'] = {'mcu-runtime': 1}


def removable_mount():
    return os.getenv('FONE_NIGHTLY_REMOVABLE_MOUNT')


def expected_profile_counts(profile):
    counts = PROFILE_COUNTS[profile]
    if 'ufs-file-integrity' not in counts or not removable_mount():
        return counts
    configured = {}
    for phase, count in counts.items():
        configured[phase] = count
        if phase == 'ufs-file-integrity':
            configured[REMOVABLE_STORAGE_PHASE] = 1
    return configured


REPORT_SUITES = {
    'qualification': 'nightly-linux',
    'qualification-linux': 'nightly-linux',
    'qualification-mcu': 'nightly-mcu',
    'qualification-mcu-system': 'nightly-mcu',
    'qualification-mcu-units': 'nightly-mcu',
}
MCU_QUALIFICATION_SECONDS = 45 * 60
WORKLOAD_PROFILE = 'peak-smoke'
# Keep time for the independent app, profile, USB/AP and hidden-Wi-Fi cases
# after the original workload/recovery allowance. Each operation remains bounded.
FUNCTIONAL_BUDGET_SECONDS = 80 * 60
CPU_ADMISSION_SECONDS = 15 * 60 + 240 + FUNCTIONAL_BUDGET_SECONDS
QUALIFICATION_SECONDS = 120 * 60
MIN_QUALIFICATION_SECONDS = 110 * 60
DISPATCH_CUTOFF_SECONDS = 150 * 60
WORKLOAD_PARAMETERS = {
    'cpu': {'seconds': 120, 'workers': 'all', 'method': 'all', 'verify': True},
    'memory': {'budget_seconds': 60, 'vm_seconds': 45, 'vm_workers': 2,
               'vm_total_mib': 512, 'verify': True, 'memtester_mib': 16, 'memtester_iterations': 1},
    'storage': {'budget_seconds': 60, 'size_mib': 128, 'verification': 'crc32c-full-write-read'},
    'network': {'seconds_per_direction': 60, 'directions': ['forward', 'reverse']},
}


@dataclass(frozen=True)
class Selection:
    phase: str
    tests: tuple[str, ...]
    checkpoint: str | None = None
    requires: tuple[str, ...] = ()
    provides: tuple[str, ...] = ()
