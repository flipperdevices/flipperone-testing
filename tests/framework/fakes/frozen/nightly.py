"""Frozen: the device state and the ordered domain calls of the golden Nightly (see the package docstring)."""
from fone_testing.domains.compute.selftests import SELFTESTS
from fone_testing.runtime.errors import Failure


BOOT_BEFORE = 'golden-boot-before'
BOOT_AFTER = 'golden-boot-after'
DMESG_BOOT = ('[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x412fd050]\n'
              '[    1.000000] golden: userspace ready\n')
# Kernel activity during the load: one I2C bus recovery and two battery-gauge errors
# (diagnostics.i2c_recoveries 1, diagnostics.battery_errors 2).
DMESG_EVENT = ('[  100.000000] rk3x-i2c: SDA held low\n'
               '[  101.000000] bq27xxx-battery 2-0055: error reading voltage\n'
               '[  102.000000] power_supply bq27xxx-0: driver failed to report `voltage_now\' property: -5\n')
DMESG_AFTER_REBOOT = ('[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x412fd050]\n'
                      '[    1.000000] golden: userspace ready after the planned reboot\n')
THERMAL_ZONE = ('soc-thermal', 45000)
CPU_FREQUENCY_KHZ = 1800000
NETWORK_COUNTERS = {'rx_bytes': 1000000, 'rx_packets': 1000, 'rx_errors': 0, 'rx_dropped': 2,
                    'tx_bytes': 2000000, 'tx_packets': 2000, 'tx_errors': 0, 'tx_dropped': 0}
RX_DROPPED_DURING_LOAD = 3


def _storage_integrity(run):
    run.reference = run.dut.storage.integrity(size_mib=128, seconds=60, retain_reference=True)['reference']


# The ordered domain calls of a Nightly, in the phase order of tests/profiles/qualification.py.
NIGHTLY_SEQUENCE = (
    ('workload-baseline', lambda run: run.dut.workloads.baseline()),
    ('kernel-activity-during-load', lambda run: (run.kernel_event(DMESG_EVENT),
                                                 run.drop_packets('end0', RX_DROPPED_DURING_LOAD))),
    ('cpu-stress', lambda run: run.dut.compute.cpu(seconds=120)),
    ('memory-integrity', lambda run: run.dut.compute.memory(memory='16M', iterations=1, seconds=60)),
    ('ufs-file-integrity', _storage_integrity),
    ('removable-file-integrity', lambda run: run.dut.storage.removable_integrity(run.removable_mount)),
    # Each direction explicitly, as the product test calls it.
    ('ethernet-forward', lambda run: run.dut.ethernet.transfer('forward')),
    ('ethernet-reverse', lambda run: run.dut.ethernet.transfer('reverse')),
    *(('kernel-selftests', lambda run, binary=binary: run.dut.compute.selftest(binary)) for binary in SELFTESTS),
    ('post-stress-health', lambda run: run.dut.workloads.health()),
    ('planned-reboot', lambda run: run.reboot(BOOT_AFTER, DMESG_AFTER_REBOOT)),
    ('ufs-after-reboot', lambda run: run.dut.storage.verify_after_reboot(run.reference, BOOT_AFTER)),
    ('health-after-reboot', lambda run: run.dut.workloads.health(expected_boot_id=BOOT_AFTER)),
)


# Sequences that end in the two conditions the host treats specially (INV-16), produced by
# today's device code, not by a hand-written reply: no SD card is visible to the removable
# stage's own discovery; the boot id changes under the load monitor (an unplanned reboot).
ABSENT_SD_SEQUENCE = (
    ('workload-baseline', lambda run: run.dut.workloads.baseline()),
    ('removable-file-integrity-without-a-card', lambda run: run.dut.storage.removable_integrity()),
)
MONITOR_FAILURE_SEQUENCE = (
    ('workload-baseline', lambda run: run.dut.workloads.baseline()),
    ('unplanned-reboot', lambda run: run.reboot(BOOT_AFTER, DMESG_AFTER_REBOOT)),
    ('cpu-stress', lambda run: run.dut.compute.cpu(seconds=120)),
)

# A kernel fault signature in the boot log: the baseline that sees it fails (TOOL-03 gate).
KERNEL_FAULT_AT_BOOT = '[    2.000000] Unable to handle kernel NULL pointer dereference at virtual address 0\n'


def _expect_failure(action):
    """A step whose domain call must fail: its Failure is the expected outcome, not the run's."""
    def step(run):
        try:
            action(run)
        except Failure:
            return
        raise AssertionError('the step was expected to fail, and it passed')
    return step


# A load stage after a failed baseline. Today's runner writes a failed baseline without a
# boot id; the adapter step records it, as a launcher that keeps the boot id of every
# baseline would, so only the baseline's status can stop the load.
FAILED_BASELINE_SEQUENCE = (
    ('kernel-fault-at-boot', lambda run: run.kernel_event(KERNEL_FAULT_AT_BOOT)),
    ('workload-baseline-fails', _expect_failure(lambda run: run.dut.workloads.baseline())),
    ('baseline-records-its-boot-id', lambda run: run.record_baseline_boot_id()),
    ('cpu-stress', lambda run: run.dut.compute.cpu(seconds=120)),
)
