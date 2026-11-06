"""Qualification selection records, phases and workload parameters."""
from dataclasses import dataclass
REQUIRED_PHASES = ('tools-preflight', 'install-candidate', 'mcu-standalone', 'mcu-runtime', 'smoke-and-tools', 'cpu-stress',
                   'memory-integrity', 'ufs-file-integrity', 'ethernet-bidirectional', 'wifi-connectivity',
                   'kernel-selftests', 'post-stress-health', 'planned-reboot', 'mcu-after-reboot',
                   'functional-features')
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
