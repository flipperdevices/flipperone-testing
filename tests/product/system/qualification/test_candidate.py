"""Linux + MCU integration qualification, ordered inside one managed lease."""
import allure
import os
import time

import pytest

from fo_testing.domains.compute.selftests import SELFTESTS
from tests.product.boot.assertions import continuous_uptime
from fo_testing.execution.profiles import CPU_ADMISSION_SECONDS
from fo_testing.runtime.errors import Failure

from tests.product.system.qualification.device_checks import LinuxDevices as DeviceChecks
from tests.product.firmware.assertions import assert_linux_identity
from tests.product.system.test_mcu_runtime import McuRuntimeChecks
from tests.product.networking.wifi.test_connectivity import TestWifiConnectivity as WifiConnectivityChecks


@pytest.mark.fo_support
@pytest.mark.nightly_phase('tools-preflight')
@pytest.mark.nightly_provides('workload-bundle')
@allure.title('Verify workload tools match the selected kernel')
def test_tool_bundle_matches_selected_kernel(suite, reporting, dut):
    if os.getenv('FO_NIGHTLY_TOOLS_OUTCOME', 'success') != 'success':
        raise Failure('Workload tool preparation failed; see the workflow build-tools step')
    dut.workloads.validate_bundle(suite.provenance['kernel']['revision'])


@allure.epic('Boot & Profiles')
@allure.feature('Firmware candidate installation')
@pytest.mark.fo_metadata(
    component='Firmware', suite='Installation', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'MCU Firmware', 'Storage'),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('install-candidate')
@pytest.mark.nightly_provides('candidate-installed', 'linux-online')
@allure.title('Prepare and verify the selected firmware candidate')
def test_candidate_installation_is_verified(reporting, dut):
    dut.firmware.install_candidate()


@allure.epic('Boot & Profiles')
@allure.feature('MCU image write verification')
@pytest.mark.fo_metadata(
    component='Firmware', suite='Installation', level='Component',
    intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('install-candidate')
@pytest.mark.nightly_requires('candidate-installed')
@pytest.mark.nightly_provides('mcu-written')
@allure.title('Verify the MCU image was written and read back')
def test_mcu_firmware_write_is_verified(reporting, dut):
    dut.firmware.verify_mcu_installation()


@allure.epic('Boot & Profiles')
@allure.feature('MCU runtime identity')
@pytest.mark.fo_metadata(
    component='Firmware', suite='Identity', level='Component',
    intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('mcu-runtime')
@pytest.mark.nightly_requires('mcu-written')
@pytest.mark.nightly_provides('candidate-ready')
@allure.title('Verify the installed MCU identity')
def test_mcu_identity_survives_installation(reporting, dut):
    dut.firmware.identity()


@pytest.mark.nightly_phase('mcu-runtime')
@pytest.mark.fo_checkpoint('mcu-before')
@pytest.mark.nightly_requires('candidate-ready')
class TestMcuBefore(McuRuntimeChecks):
    checkpoint = 'before'

    @pytest.mark.fo_support
    @allure.title('Record the MCU uptime baseline')
    @pytest.mark.nightly_provides('mcu-uptime')
    def test_mcu_uptime_baseline(self, suite, reporting, dut):
        suite.mcu_uptime_before = dut.boot.uptime()
        suite.mcu_uptime_clock = time.monotonic()

    @allure.epic('Platform')
    @allure.feature('Embedded firmware selftests')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Selftests', level='Component',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware',),
        interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
    )
    @allure.title('Verify the MCU embedded tests pass')
    def test_mcu_embedded_unit_tests(self, reporting, dut):
        # The firmware exposes one aggregate command, not individually invocable tests.
        dut.firmware.unit_tests()


@allure.epic('Boot & Profiles')
@allure.feature('Linux runtime identity')
@pytest.mark.fo_metadata(
    component='Firmware', suite='Identity', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('smoke-and-tools')
@pytest.mark.nightly_requires('candidate-ready', 'linux-online')
@pytest.mark.nightly_provides('linux-baseline')
@allure.title('Verify the selected Linux runtime identity')
def test_candidate_identity(suite, reporting, dut):
    suite.before = dut.linux.identity('before')
    assert_linux_identity(suite.before, suite.expected, reporting)


@pytest.mark.nightly_phase('smoke-and-tools')
@pytest.mark.fo_checkpoint('before')
@pytest.mark.nightly_requires('linux-baseline', 'linux-online')
class TestBeforeDevices(DeviceChecks):
    """Each built-in device must initialize on the installed candidate."""


@pytest.mark.fo_support
@pytest.mark.nightly_phase('smoke-and-tools')
@pytest.mark.nightly_requires('linux-baseline', 'linux-online', 'workload-bundle')
@pytest.mark.nightly_provides('workload-baseline', 'workloads-safe')
@allure.title('Prepare workload tools and record the baseline')
def test_workload_tools_and_baseline(suite, reporting, dut):
    dut.workloads.install(suite.provenance['kernel']['revision'])
    dut.workloads.baseline()


@allure.epic('Platform')
@allure.feature('CPU computation under load')
@pytest.mark.fo_metadata(
    component='CPU', suite='Stability', level='Component',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('cpu-stress')
@pytest.mark.nightly_requires('workload-baseline', 'workloads-safe', 'linux-online')
@allure.title('Verify CPU computation under stress')
def test_cpu_stress_verification(suite, reporting, dut):
    if suite.remaining(CPU_ADMISSION_SECONDS) < CPU_ADMISSION_SECONDS:
        raise Failure('insufficient overall budget: mandatory workloads require a 15-minute reserve')
    dut.compute.cpu(seconds=120)


@allure.epic('Platform')
@allure.feature('Memory integrity under load')
@pytest.mark.fo_metadata(
    component='RAM', suite='Integrity', level='Component',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('memory-integrity')
@pytest.mark.nightly_requires('workload-baseline', 'workloads-safe', 'linux-online')
@allure.title('Verify RAM stress and a complete integrity pass')
def test_ram_stress_and_complete_integrity_pass(reporting, dut):
    dut.compute.memory(memory='16M', iterations=1, seconds=60)


@allure.epic('Platform')
@allure.feature('UFS file integrity')
@pytest.mark.fo_metadata(
    component='Storage', suite='Integrity', level='Component',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Storage'),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('ufs-file-integrity')
@pytest.mark.nightly_requires('workload-baseline', 'workloads-safe', 'linux-online')
@allure.title('Verify UFS file write and CRC32C readback')
def test_ufs_file_write_and_crc32c_read(reporting, dut):
    dut.storage.integrity(size_mib=128, seconds=60)


@allure.epic('Networking')
@allure.feature('Ethernet traffic')
@pytest.mark.fo_metadata(
    component='Ethernet', suite='Connectivity', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Network', 'Ethernet'),
    interfaces=('CLI', 'Ethernet'), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('ethernet-bidirectional')
@pytest.mark.nightly_requires('workload-baseline', 'workloads-safe', 'linux-online')
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
@allure.title('Ethernet transfer: {direction}')
def test_ethernet_transfer(direction, reporting, dut):
    dut.ethernet.transfer(direction)


@pytest.mark.nightly_phase('wifi-connectivity')
@pytest.mark.nightly_requires('linux-baseline', 'linux-online', 'wifi-control')
class TestWifiConnectivity(WifiConnectivityChecks):
    """Open/WPA2/WPA3, switching and reconfiguration share one safe AP fixture."""


@allure.epic('Platform')
@allure.feature('Linux kernel selftests')
@pytest.mark.fo_metadata(
    component='Kernel', suite='Selftests', level='Component',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('kernel-selftests')
@pytest.mark.nightly_requires('workload-baseline', 'workloads-safe', 'linux-online')
@pytest.mark.parametrize('binary', SELFTESTS, ids=lambda value: value.rsplit('/', 1)[-1])
@allure.title('Kernel selftest: {binary}')
def test_kernel_selftest(binary, reporting, dut):
    dut.compute.selftest(binary)


@allure.epic('Platform')
@allure.feature('Kernel health after workloads')
@pytest.mark.fo_metadata(
    component='Kernel', suite='Recovery', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('post-stress-health')
@pytest.mark.nightly_requires('workload-baseline', 'linux-online')
@allure.title('Verify Linux kernel health after stress')
def test_post_stress_kernel_health(reporting, dut):
    dut.workloads.health()


@allure.epic('Boot & Profiles')
@allure.feature('Linux boot continuity')
@pytest.mark.fo_metadata(
    component='Boot', suite='Stability', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('post-stress-health')
@pytest.mark.nightly_requires('linux-baseline', 'linux-online')
@allure.title('Verify Linux identity and boot continuity after stress')
def test_candidate_identity_and_boot_remain_unchanged(suite, reporting, dut):
    after = dut.linux.identity('after-stress')
    assert_linux_identity(after, suite.expected, reporting)
    assert after.boot_id == suite.before.boot_id, 'Unexpected reboot during workloads'


@pytest.mark.nightly_phase('post-stress-health')
@pytest.mark.fo_checkpoint('after-stress')
@pytest.mark.nightly_requires('linux-baseline', 'linux-online')
class TestAfterStressDevices(DeviceChecks):
    """The same built-in device assertions after the workloads."""


@allure.epic('Boot & Profiles')
@allure.feature('Linux reboot recovery')
@pytest.mark.fo_metadata(
    component='Boot', suite='Recovery', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'MCU Firmware', 'Storage'),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.nightly_requires('candidate-ready', 'linux-online')
@pytest.mark.nightly_provides('linux-rebooted')
@allure.title('Verify the candidate returns after a planned reboot')
def test_planned_reboot_returns_candidate(suite, reporting, dut):
    # A failed continuity check must not let an earlier unexpected reboot count
    # as this planned reboot. Capture the current boot immediately before it.
    before_reboot = dut.linux.identity('before-reboot')
    assert_linux_identity(before_reboot, suite.expected, reporting)
    suite.after_reboot = dut.boot.reboot(suite.expected, before_reboot.boot_id)


@allure.epic('Platform')
@allure.feature('Kernel health after reboot')
@pytest.mark.fo_metadata(
    component='Kernel', suite='Recovery', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.nightly_requires('linux-rebooted', 'workload-baseline', 'linux-online')
@allure.title('Verify Linux kernel health after reboot')
def test_kernel_health_after_planned_reboot(suite, reporting, dut):
    dut.workloads.health(expected_boot_id=suite.after_reboot.boot_id)


@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.fo_checkpoint('after-reboot')
@pytest.mark.nightly_requires('linux-rebooted', 'linux-online')
class TestAfterRebootDevices(DeviceChecks):
    """The same built-in device assertions after the expected reboot."""


@allure.epic('Boot & Profiles')
@allure.feature('USB availability after reboot')
@pytest.mark.fo_metadata(
    component='USB', suite='Recovery', level='Integration',
    intent="Technical", primary_system='Flipper One Device', systems=('Flipper One Device', 'CPU Linux', 'MCU Firmware'),
    interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
)
@pytest.mark.nightly_phase('planned-reboot')
@pytest.mark.nightly_requires('linux-rebooted')
@allure.title('Verify the DUT USB device returns after reboot')
def test_dut_usb_returns_after_reboot(reporting, dut):
    dut.lab.wait_usb()


@pytest.mark.nightly_phase('mcu-after-reboot')
@pytest.mark.fo_checkpoint('mcu-after-reboot')
@pytest.mark.nightly_requires('candidate-ready', 'linux-rebooted')
class TestMcuAfterReboot(McuRuntimeChecks):
    checkpoint = 'after-reboot'

    @allure.epic('Boot & Profiles')
    @allure.feature('MCU identity through Linux reboot')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Recovery', level='Integration',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware', 'CPU Linux'),
        interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
    )
    @allure.title('Verify MCU identity after Linux reboot')
    def test_mcu_candidate_identity_after_linux_reboot(self, reporting, dut):
        dut.firmware.identity(checkpoint=self.checkpoint)

    @allure.epic('Platform')
    @allure.feature('MCU continuity through Linux workloads')
    @pytest.mark.fo_metadata(
        component='MCU', suite='Stability', level='Integration',
        intent="Technical", primary_system='MCU Firmware', systems=('MCU Firmware', 'CPU Linux'),
        interfaces=('CLI',), release_lanes=('Nightly', 'Regression'), criticality='Core',
    )
    @allure.title('Verify MCU uptime continuity through Linux workloads')
    @pytest.mark.nightly_requires('mcu-uptime')
    def test_mcu_did_not_reset_during_linux_workloads(self, suite, reporting, dut):
        current = dut.boot.uptime(checkpoint=self.checkpoint)
        continuous_uptime(suite.mcu_uptime_before, current,
                              time.monotonic() - suite.mcu_uptime_clock)
