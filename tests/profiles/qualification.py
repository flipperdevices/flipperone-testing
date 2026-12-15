"""Qualification selections; scenarios and metadata live in the component and e2e suites."""
from fone_testing.execution.profiles import Selection

MCU_QUALIFICATION_SECONDS = 45 * 60
FUNCTIONAL_BUDGET_SECONDS = 170 * 60
CPU_ADMISSION_SECONDS = 15 * 60 + 240 + FUNCTIONAL_BUDGET_SECONDS
QUALIFICATION_SECONDS = 210 * 60
MIN_QUALIFICATION_SECONDS = 200 * 60
DISPATCH_CUTOFF_SECONDS = 250 * 60

DEVICES = (
    'tests/linux/audio/test_initialization.py::TestAudioInitialization',
    'tests/linux/firmware/test_initialization.py::TestFirmwareInitialization',
    'tests/linux/networking/ethernet/test_initialization.py::TestEthernetInitialization',
    'tests/linux/networking/wifi/test_initialization.py::TestWifiInitialization',
    'tests/linux/networking/bluetooth/test_initialization.py::TestBluetoothInitialization',
    'tests/linux/display/test_initialization.py::TestDisplayInitialization',
    'tests/linux/compute/test_initialization.py::TestComputeInitialization',
    'tests/linux/compute/test_initialization.py::TestProcessorInitialization',
    'tests/linux/controls/test_initialization.py::TestControlsInitialization',
    'tests/linux/boot/test_initialization.py::TestClockInitialization',
    'tests/linux/storage/test_initialization.py::TestStorageInitialization',
    'tests/linux/power/test_initialization.py::TestPowerInitialization',
    'tests/linux/system/test_initialization.py::TestUsbInitialization',
)
MCU = 'tests/mcu/test_runtime.py::TestMcuRuntime::'
# hmi_test is newer than the lab's baseline MCU firmware, so only candidate runs select it.
MCU_DIAGNOSTICS = tuple(MCU + name for name in (
    'test_thread_stack_headroom', 'test_cpu_control_apps_registered',
)) + ('tests/mcu/test_haptic.py::TestMcuHaptic',)
# The power ICs are shared, so only a checkpoint with Linux stopped can read them.
MCU_POWER = (
    MCU + 'test_power_readings_within_limits',
    'tests/mcu/test_power.py::TestMcuPowerBus',
)
INSTALL = 'tests/linux/firmware/test_installation.py::'
COMPUTE = 'tests/linux/compute/'
BOOT = 'tests/linux/boot/test_recovery.py::'
STORAGE = 'tests/linux/storage/test_integrity.py::TestStorageIntegrity::'
REMOVABLE_STORAGE = (
    Selection('removable-file-integrity', ('tests/linux/storage/test_integrity.py::TestRemovableStorageIntegrity',),
              runtime='linux', optional_resources=('SD card',)),
)
TOOLS = 'tests/preparation/test_workloads.py::'
RUNTIME = 'tests/preparation/test_runtime_state.py::'

TOOLS_PREFLIGHT = (
    Selection('tools-preflight', (TOOLS + 'test_tool_bundle_matches_selected_kernel',)),
)
INSTALL_CANDIDATE = (
    Selection('install-candidate', (INSTALL + 'TestCandidateInstallation',), stop_on_failure=True),
    Selection('install-candidate', ('tests/mcu/test_installation.py::TestMcuImageWrite',), stop_on_failure=True),
)
MCU_STANDALONE = (
    Selection('mcu-standalone', (RUNTIME + 'test_mcu_standalone_is_ready',), 'mcu-standalone'),
    Selection('mcu-standalone', (MCU + 'test_prepared_mcu_identity',), 'mcu-standalone',
              runtime='mcu-standalone'),
    Selection('mcu-standalone', (MCU + 'test_mcu_runtime',), 'mcu-standalone',
              runtime='mcu-standalone'),
    Selection('mcu-standalone', (MCU + 'test_embedded_unit_tests',), 'mcu-standalone',
              runtime='mcu-standalone'),
    Selection('mcu-standalone', (MCU + 'test_uptime_continuity',), 'mcu-standalone',
              runtime='mcu-standalone'),
    Selection('mcu-standalone', MCU_DIAGNOSTICS, 'mcu-standalone',
              runtime='mcu-standalone'),
    # Linux is stopped, so the MCU alone drives the shared power bus.
    Selection('mcu-standalone', MCU_POWER, 'mcu-standalone',
              runtime='mcu-standalone'),
    # Restart Linux even when standalone preparation or an MCU check failed.
    Selection('mcu-standalone', (RUNTIME + 'test_linux_returns_after_mcu_standalone',)),
)
MCU_IDENTITY = Selection('mcu-runtime', (MCU + 'test_prepared_mcu_identity',), 'mcu-before',
                         runtime='mcu')
MCU_UPTIME = Selection('mcu-runtime', ('tests/preparation/test_mcu.py::test_mcu_uptime_baseline',), 'mcu-before')
MCU_RUNTIME = (
    MCU_IDENTITY,
    Selection('mcu-runtime', ('tests/linux/firmware/test_identity.py::test_prepared_linux_identity',),
              'mcu-before',
              runtime='linux'),
    Selection('mcu-runtime', ('tests/e2e/interconnect/test_mcu_interconnect.py::TestMcuInterconnect',),
              'mcu-before',
              runtime='linux'),
    Selection('mcu-runtime', (MCU + 'test_mcu_runtime',), 'mcu-before',
              runtime='mcu'),
    MCU_UPTIME,
    Selection('mcu-runtime', (MCU + 'test_embedded_unit_tests',), 'mcu-before',
              runtime='mcu'),
    Selection('mcu-runtime', MCU_DIAGNOSTICS, 'mcu-before',
              runtime='mcu'),
)
LINUX_RUNTIME = (
    Selection('smoke-and-tools', ('tests/linux/firmware/test_identity.py::test_prepared_linux_identity',), 'before',
              runtime='linux'),
    Selection('smoke-and-tools', DEVICES, 'before',
              runtime='linux'),
    Selection('smoke-and-tools', (
        'tests/linux/compute/test_baseline.py',
        'tests/linux/power/test_baseline.py',
        'tests/linux/system/test_baseline.py',
    ), 'before', runtime='linux'),
    Selection('smoke-and-tools', (TOOLS + 'test_workload_tools_and_baseline',),
              runtime='linux'),
    Selection('cpu-stress', (COMPUTE + 'test_workloads.py::TestCpuWorkload',),
              runtime='linux', minimum_remaining_seconds=CPU_ADMISSION_SECONDS),
    Selection('memory-integrity', (COMPUTE + 'test_workloads.py::TestMemoryWorkload',),
              runtime='linux'),
    Selection('ufs-file-integrity', (STORAGE + 'test_ufs_file_write_and_crc32c_read',),
              runtime='linux'),
    *REMOVABLE_STORAGE,
    Selection('ethernet-bidirectional', ('tests/linux/networking/ethernet/test_traffic.py::TestEthernetTraffic',),
              runtime='linux'),
    Selection('wifi-connectivity', ('tests/linux/networking/wifi/test_connectivity.py::TestWifiConnectivity',),
              runtime='linux'),
    Selection('kernel-selftests', (COMPUTE + 'test_selftests.py::TestKernelSelftests',),
              runtime='linux'),
    Selection('post-stress-health', (COMPUTE + 'test_health.py::TestKernelHealthAfterLoad',),
              runtime='linux'),
    Selection('post-stress-health', (BOOT + 'TestLinuxBootContinuity',),
              runtime='linux'),
    Selection('post-stress-health', DEVICES, 'after-stress',
              runtime='linux'),
    Selection('planned-reboot', (BOOT + 'TestLinuxRebootRecovery',),
              runtime='linux'),
    Selection('planned-reboot', (STORAGE + 'test_ufs_file_persists_after_reboot',), 'after-reboot',
              runtime='linux'),
    Selection('planned-reboot', (COMPUTE + 'test_health.py::TestKernelHealthAfterReboot',),
              runtime='linux'),
    Selection('planned-reboot', DEVICES, 'after-reboot',
              runtime='linux'),
    Selection('planned-reboot', ('tests/linux/system/test_usb.py::TestUsbRecovery',),
              runtime='linux'),
    Selection('mcu-after-reboot', (MCU + 'test_mcu_runtime',), 'mcu-after-reboot',
              runtime='mcu'),
    Selection('mcu-after-reboot', (MCU + 'test_prepared_mcu_identity',), 'mcu-after-reboot',
              runtime='mcu'),
    Selection('mcu-after-reboot', (MCU + 'test_uptime_continuity',), 'mcu-after-reboot',
              runtime='mcu'),
    Selection('mcu-after-reboot', MCU_DIAGNOSTICS, 'mcu-after-reboot',
              runtime='mcu'),
    # These tests share the installed candidate and lease. Keep their mutations
    # after workload/boot continuity checks, without requiring an earlier verdict.
    Selection('functional-features', (
        'tests/flipctl/test_apps.py',
        'tests/e2e/mediabox/test_lifecycle.py',
        'tests/linux/profiles/test_lifecycle.py',
        'tests/linux/profiles/test_catalog.py',
        'tests/e2e/profiles/test_boot_lifecycle.py',
        'tests/e2e/mediabox/test_mediabox_hdmi.py',
        'tests/linux/networking/links/test_functional_links.py',
    ), runtime='linux'),
    Selection('functional-features', (
        'tests/linux/networking/wifi/test_connectivity.py::TestWifiStationTransfer',
        'tests/linux/networking/wifi/test_connectivity.py::TestHiddenWifiConnectivity',
    ), runtime='linux'),
    Selection('user-update', ('tests/e2e/user_update/test_user_update.py',),
              runtime='linux'),
)

CONSOLE_DIAGNOSTICS = (Selection('console-diagnostics', (
    'tests/e2e/test_console.py::test_no_critical_console_faults',)),)

# The Linux job retains the paired MCU observations needed for reboot recovery.
LINUX_QUALIFICATION = TOOLS_PREFLIGHT + INSTALL_CANDIDATE + (MCU_IDENTITY, MCU_UPTIME) + LINUX_RUNTIME + CONSOLE_DIAGNOSTICS
MCU_CHECKS = INSTALL_CANDIDATE + MCU_STANDALONE + MCU_RUNTIME
MCU_QUALIFICATION = MCU_CHECKS + CONSOLE_DIAGNOSTICS
# Run the Linux-online unit command as a separate CI step on the same lease.
# Keep standalone embedded units in their original standalone checkpoint.
MCU_UNITS = tuple(selection for selection in MCU_RUNTIME
                  if selection.tests == (MCU + 'test_embedded_unit_tests',)) + (
    Selection('console-diagnostics', CONSOLE_DIAGNOSTICS[0].tests, 'units-final'),)
MCU_SYSTEM = tuple(selection for selection in MCU_CHECKS if selection not in MCU_UNITS) + (
    Selection('console-diagnostics', CONSOLE_DIAGNOSTICS[0].tests, 'system-final'),)
QUALIFICATION = TOOLS_PREFLIGHT + MCU_CHECKS + LINUX_RUNTIME + CONSOLE_DIAGNOSTICS
