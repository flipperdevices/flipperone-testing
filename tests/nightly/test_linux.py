"""Atomic Linux qualification checks, executed in order inside one managed lease."""
import importlib.util
import time
from pathlib import Path

import pytest

from nightly.dut_runner import SELFTESTS
from nightly import mcu
from nightly.run import check_mcu_prepare, read_json
from nightly.run import CPU_ADMISSION_SECONDS, Failure


# Reuse the real assertions and their parametrization; no JUnit or report import.
spec = importlib.util.spec_from_file_location('_nightly_device_checks',
    Path(__file__).parents[1] / 'preparation/test_linux_devices.py')
device_checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(device_checks)


class DeviceChecks:
    pass


for name, value in vars(device_checks).items():
    if name.startswith('test_') and callable(value):
        setattr(DeviceChecks, name, staticmethod(value))


@pytest.mark.nightly_phase('tools-preflight')
def test_tool_bundle_matches_selected_kernel(suite):
    suite.validate_tools(suite.provenance['kernel']['revision'])


@pytest.mark.nightly_phase('install-candidate')
def test_candidate_installation_is_verified(suite, reporting):
    with reporting.step('Prepare, flash, and verify the selected Linux image'):
        suite.install_candidate()


@pytest.mark.nightly_phase('install-candidate')
def test_mcu_firmware_write_is_verified(suite):
    check_mcu_prepare(suite.candidate, read_json(suite.output / 'prepared.json'))


@pytest.mark.nightly_phase('smoke-and-tools')
def test_candidate_identity(suite):
    suite.before = suite.identity(suite.expected, 'before')


@pytest.mark.nightly_phase('smoke-and-tools')
def test_mcu_identity_survives_installation(suite):
    suite.check_mcu_identity()


@pytest.mark.nightly_phase('smoke-and-tools')
@pytest.mark.fo_checkpoint('before')
class TestBeforeDevices(DeviceChecks):
    """Each built-in device must initialize on the installed candidate."""


@pytest.mark.nightly_phase('smoke-and-tools')
def test_workload_tools_and_baseline(suite):
    suite.upload_tools(suite.provenance['kernel']['revision'])
    suite.remote_stage('baseline', timeout=90)


class McuRuntimeChecks:
    @pytest.mark.parametrize('command,parser', [('free', mcu.heap), ('power info', mcu.power),
                                              ('desktop get_run_app', mcu.desktop)],
                             ids=['heap', 'power', 'desktop'])
    def test_mcu_runtime(self, suite, command, parser):
        suite.mcu_check(command, parser, checkpoint=self.checkpoint)


@pytest.mark.nightly_phase('mcu-runtime')
@pytest.mark.fo_checkpoint('mcu-before')
class TestMcuBefore(McuRuntimeChecks):
    checkpoint = 'before'

    def test_mcu_uptime_baseline(self, suite):
        suite.mcu_uptime_before = suite.mcu_check('uptime', mcu.uptime)
        suite.mcu_uptime_clock = time.monotonic()

    def test_mcu_embedded_unit_tests(self, suite):
        # The firmware exposes one aggregate command, not individually invocable tests.
        suite.mcu_check('unit_tests', mcu.unit_tests, timeout=60)


@pytest.mark.nightly_phase('cpu-stress')
def test_cpu_stress_verification(suite):
    if suite.remaining(CPU_ADMISSION_SECONDS) < CPU_ADMISSION_SECONDS:
        raise Failure('insufficient overall budget: mandatory workloads require a 15-minute reserve')
    suite.remote_stage('cpu', '--seconds', '120', timeout=160)


@pytest.mark.nightly_phase('memory-integrity')
def test_ram_stress_and_complete_integrity_pass(suite):
    suite.remote_stage('memory', '--memory', '16M', '--iterations', '1', '--timeout', '60', timeout=90)


@pytest.mark.nightly_phase('ufs-file-integrity')
def test_ufs_file_write_and_crc32c_read(suite):
    suite.remote_stage('storage', '--size-mib', '128', '--timeout', '60', timeout=90)


@pytest.mark.nightly_phase('ethernet-bidirectional')
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_ethernet_transfer(suite, direction):
    suite.network_test(direction)


@pytest.mark.nightly_phase('kernel-selftests')
@pytest.mark.parametrize('binary', SELFTESTS, ids=lambda value: value.rsplit('/', 1)[-1])
def test_kernel_selftest(suite, binary):
    suite.remote_stage('selftests', '--selftest-dir', suite.remote + '/tools/selftests',
                       '--test', binary, timeout=160)


@pytest.mark.nightly_phase('post-stress-health')
def test_post_stress_kernel_health(suite):
    suite.remote_stage('final-check', timeout=90)


@pytest.mark.nightly_phase('post-stress-health')
def test_candidate_identity_and_boot_remain_unchanged(suite):
    after = suite.identity(suite.expected, 'after-stress')
    assert after['boot_id'] == suite.before['boot_id'], 'Unexpected reboot during workloads'


@pytest.mark.nightly_phase('post-stress-health')
@pytest.mark.fo_checkpoint('after-stress')
class TestAfterStressDevices(DeviceChecks):
    """The same built-in device assertions after the workloads."""


@pytest.mark.nightly_phase('planned-reboot')
def test_planned_reboot_returns_candidate(suite, reporting):
    with reporting.step('Request reboot and wait for the candidate identity to return'):
        suite.after_reboot = suite.reboot(suite.expected, suite.before['boot_id'])


@pytest.mark.nightly_phase('planned-reboot')
def test_kernel_health_after_planned_reboot(suite):
    suite.remote_stage('final-check', '--expected-boot-id', suite.after_reboot['boot_id'], timeout=90)


@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.fo_checkpoint('after-reboot')
class TestAfterRebootDevices(DeviceChecks):
    """The same built-in device assertions after the expected reboot."""


@pytest.mark.nightly_phase('planned-reboot')
def test_dut_usb_returns_after_reboot(suite):
    suite.command(['fo', 'wait', 'dut0', 'dut-usb', '--timeout', '30'], 'usb-after-reboot', timeout=35)


@pytest.mark.nightly_phase('mcu-after-reboot')
@pytest.mark.fo_checkpoint('mcu-after-reboot')
class TestMcuAfterReboot(McuRuntimeChecks):
    checkpoint = 'after-reboot'

    def test_mcu_candidate_identity_after_linux_reboot(self, suite):
        suite.check_mcu_identity(checkpoint=self.checkpoint)

    def test_mcu_did_not_reset_during_linux_workloads(self, suite):
        current = suite.mcu_check('uptime', mcu.uptime, checkpoint=self.checkpoint)
        mcu.continuous_uptime(suite.mcu_uptime_before, current,
                              time.monotonic() - suite.mcu_uptime_clock)
