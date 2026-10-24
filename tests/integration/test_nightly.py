"""Linux + MCU integration qualification, ordered inside one managed lease."""
from reporting.steps import step
import time

import pytest

from nightly.dut_runner import SELFTESTS
from nightly import mcu
from nightly.run import CPU_ADMISSION_SECONDS, Failure

from system_tests.checks.linux import LinuxDevices as DeviceChecks, assert_linux_identity
from system_tests.checks.mcu import McuRuntimeChecks
from system_tests.checks.wifi import WifiConnectivityChecks


@pytest.mark.nightly_phase('tools-preflight')
@step('Verify workload tools match the selected kernel')
def test_tool_bundle_matches_selected_kernel(suite, reporting, dut):
    dut.workloads.validate_bundle(suite.provenance['kernel']['revision'])


@pytest.mark.nightly_phase('install-candidate')
@step('Prepare and verify the selected firmware candidate')
def test_candidate_installation_is_verified(reporting, dut):
    dut.lab.install_candidate()


@pytest.mark.nightly_phase('install-candidate')
@step('Verify the MCU image was written and read back')
def test_mcu_firmware_write_is_verified(reporting, dut):
    dut.lab.verify_mcu_installation()


@pytest.mark.nightly_phase('mcu-runtime')
@step('Verify the installed MCU identity')
def test_mcu_identity_survives_installation(reporting, dut):
    dut.mcu.identity()


@pytest.mark.nightly_phase('mcu-runtime')
@pytest.mark.fo_checkpoint('mcu-before')
class TestMcuBefore(McuRuntimeChecks):
    checkpoint = 'before'

    @step('Record the MCU uptime baseline')
    def test_mcu_uptime_baseline(self, suite, reporting, dut):
        suite.mcu_uptime_before = dut.mcu.uptime()
        suite.mcu_uptime_clock = time.monotonic()

    @step('Verify the MCU embedded tests pass')
    def test_mcu_embedded_unit_tests(self, reporting, dut):
        # The firmware exposes one aggregate command, not individually invocable tests.
        dut.mcu.unit_tests()


@pytest.mark.nightly_phase('smoke-and-tools')
@step('Verify the selected Linux runtime identity')
def test_candidate_identity(suite, reporting, dut):
    suite.before = dut.linux.identity('before')
    assert_linux_identity(suite.before, suite.expected, reporting)


@pytest.mark.nightly_phase('smoke-and-tools')
@pytest.mark.fo_checkpoint('before')
class TestBeforeDevices(DeviceChecks):
    """Each built-in device must initialize on the installed candidate."""


@pytest.mark.nightly_phase('smoke-and-tools')
@step('Prepare workload tools and record the baseline')
def test_workload_tools_and_baseline(suite, reporting, dut):
    dut.workloads.install(suite.provenance['kernel']['revision'])
    dut.workloads.baseline()


@pytest.mark.nightly_phase('cpu-stress')
@step('Verify CPU computation under stress')
def test_cpu_stress_verification(suite, reporting, dut):
    if suite.remaining(CPU_ADMISSION_SECONDS) < CPU_ADMISSION_SECONDS:
        raise Failure('insufficient overall budget: mandatory workloads require a 15-minute reserve')
    dut.workloads.cpu(seconds=120)


@pytest.mark.nightly_phase('memory-integrity')
@step('Verify RAM stress and a complete integrity pass')
def test_ram_stress_and_complete_integrity_pass(reporting, dut):
    dut.workloads.memory(memory='16M', iterations=1, seconds=60)


@pytest.mark.nightly_phase('ufs-file-integrity')
@step('Verify UFS file write and CRC32C readback')
def test_ufs_file_write_and_crc32c_read(reporting, dut):
    dut.workloads.storage(size_mib=128, seconds=60)


@pytest.mark.nightly_phase('ethernet-bidirectional')
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
@step('Verify a complete Ethernet transfer')
def test_ethernet_transfer(direction, reporting, dut):
    dut.ethernet.transfer(direction)


@pytest.mark.nightly_phase('wifi-connectivity')
class TestWifiConnectivity(WifiConnectivityChecks):
    """Open/WPA2/WPA3, switching and reconfiguration share one safe AP fixture."""


@pytest.mark.nightly_phase('kernel-selftests')
@pytest.mark.parametrize('binary', SELFTESTS, ids=lambda value: value.rsplit('/', 1)[-1])
@step('Verify the selected kernel selftest')
def test_kernel_selftest(binary, reporting, dut):
    dut.workloads.selftest(binary)


@pytest.mark.nightly_phase('post-stress-health')
@step('Verify Linux kernel health after stress')
def test_post_stress_kernel_health(reporting, dut):
    dut.workloads.health()


@pytest.mark.nightly_phase('post-stress-health')
@step('Verify Linux identity and boot continuity after stress')
def test_candidate_identity_and_boot_remain_unchanged(suite, reporting, dut):
    after = dut.linux.identity('after-stress')
    assert_linux_identity(after, suite.expected, reporting)
    assert after.boot_id == suite.before.boot_id, 'Unexpected reboot during workloads'


@pytest.mark.nightly_phase('post-stress-health')
@pytest.mark.fo_checkpoint('after-stress')
class TestAfterStressDevices(DeviceChecks):
    """The same built-in device assertions after the workloads."""


@pytest.mark.nightly_phase('planned-reboot')
@step('Verify the candidate returns after a planned reboot')
def test_planned_reboot_returns_candidate(suite, reporting, dut):
    suite.after_reboot = dut.linux.reboot(suite.expected, suite.before.boot_id)


@pytest.mark.nightly_phase('planned-reboot')
@step('Verify Linux kernel health after reboot')
def test_kernel_health_after_planned_reboot(suite, reporting, dut):
    dut.workloads.health(expected_boot_id=suite.after_reboot.boot_id)


@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.fo_checkpoint('after-reboot')
class TestAfterRebootDevices(DeviceChecks):
    """The same built-in device assertions after the expected reboot."""


@pytest.mark.nightly_phase('planned-reboot')
@step('Verify the DUT USB device returns after reboot')
def test_dut_usb_returns_after_reboot(reporting, dut):
    dut.lab.wait_usb()


@pytest.mark.nightly_phase('mcu-after-reboot')
@pytest.mark.fo_checkpoint('mcu-after-reboot')
class TestMcuAfterReboot(McuRuntimeChecks):
    checkpoint = 'after-reboot'

    @step('Verify MCU identity after Linux reboot')
    def test_mcu_candidate_identity_after_linux_reboot(self, reporting, dut):
        dut.mcu.identity(checkpoint=self.checkpoint)

    @step('Verify MCU uptime continuity through Linux workloads')
    def test_mcu_did_not_reset_during_linux_workloads(self, suite, reporting, dut):
        current = dut.mcu.uptime(checkpoint=self.checkpoint)
        mcu.continuous_uptime(suite.mcu_uptime_before, current,
                              time.monotonic() - suite.mcu_uptime_clock)
