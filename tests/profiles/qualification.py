"""Qualification selections; scenarios and metadata live in tests/product."""
from fone_testing.execution.profiles import CPU_ADMISSION_SECONDS, Selection

DEVICES = (
    'tests/product/audio/test_initialization.py::TestAudioInitialization',
    'tests/product/firmware/test_initialization.py::TestFirmwareInitialization',
    'tests/product/networking/ethernet/test_initialization.py::TestEthernetInitialization',
    'tests/product/networking/wifi/test_initialization.py::TestWifiInitialization',
    'tests/product/networking/bluetooth/test_initialization.py::TestBluetoothInitialization',
    'tests/product/display/test_initialization.py::TestDisplayInitialization',
    'tests/product/compute/test_initialization.py::TestComputeInitialization',
    'tests/product/compute/test_initialization.py::TestProcessorInitialization',
    'tests/product/controls/test_initialization.py::TestControlsInitialization',
    'tests/product/boot/test_initialization.py::TestClockInitialization',
    'tests/product/storage/test_initialization.py::TestStorageInitialization',
    'tests/product/power/test_initialization.py::TestPowerInitialization',
    'tests/product/system/test_initialization.py::TestUsbInitialization',
)
MCU = 'tests/product/system/test_mcu_runtime.py::TestMcuRuntime::'
# hmi_test is newer than the lab's baseline MCU firmware, so only candidate runs select it.
MCU_DIAGNOSTICS = tuple(MCU + name for name in (
    'test_thread_stack_headroom', 'test_cpu_control_apps_registered',
)) + ('tests/product/controls/test_mcu_haptic.py::TestMcuHaptic',)
# The power ICs are shared, so only a checkpoint with Linux stopped can read them.
MCU_POWER = (
    MCU + 'test_power_readings_within_limits',
    'tests/product/power/test_mcu_standalone.py::TestMcuPowerBus',
)
INSTALL = 'tests/product/firmware/test_installation.py::'
COMPUTE = 'tests/product/compute/'
BOOT = 'tests/product/boot/test_recovery.py::'
STORAGE = 'tests/product/storage/test_integrity.py::TestStorageIntegrity::'
REMOVABLE_STORAGE = (
    Selection('removable-file-integrity', ('tests/product/storage/test_integrity.py::TestRemovableStorageIntegrity',),
              runtime='linux', optional_resources=('SD card',)),
)
TOOLS = 'tests/support/test_workloads.py::'
RUNTIME = 'tests/support/test_runtime_state.py::'

TOOLS_PREFLIGHT = (
    Selection('tools-preflight', (TOOLS + 'test_tool_bundle_matches_selected_kernel',)),
)
INSTALL_CANDIDATE = (
    Selection('install-candidate', (INSTALL + 'TestCandidateInstallation',), stop_on_failure=True),
    Selection('install-candidate', (INSTALL + 'TestMcuImageWrite',), stop_on_failure=True),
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
MCU_UPTIME = Selection('mcu-runtime', ('tests/support/test_mcu.py::test_mcu_uptime_baseline',), 'mcu-before')
MCU_RUNTIME = (
    MCU_IDENTITY,
    Selection('mcu-runtime', ('tests/product/firmware/test_identity.py::test_prepared_linux_identity',),
              'mcu-before',
              runtime='linux'),
    Selection('mcu-runtime', ('tests/product/controls/test_mcu_interconnect.py::TestMcuInterconnect',),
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
    Selection('smoke-and-tools', ('tests/product/firmware/test_identity.py::test_prepared_linux_identity',), 'before',
              runtime='linux'),
    Selection('smoke-and-tools', DEVICES, 'before',
              runtime='linux'),
    Selection('smoke-and-tools', (
        'tests/product/compute/test_baseline.py',
        'tests/product/power/test_baseline.py',
        'tests/product/system/test_baseline.py',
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
    Selection('ethernet-bidirectional', ('tests/product/networking/ethernet/test_traffic.py::TestEthernetTraffic',),
              runtime='linux'),
    Selection('wifi-connectivity', ('tests/product/networking/wifi/test_connectivity.py::TestWifiConnectivity',),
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
    Selection('planned-reboot', ('tests/product/system/test_usb.py::TestUsbRecovery',),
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
        'tests/product/applications/test_flipctl.py',
        'tests/product/applications/test_mediabox.py',
        'tests/product/profiles/test_lifecycle.py',
        'tests/product/profiles/test_catalog.py',
        'tests/product/profiles/test_boot_lifecycle.py',
        'tests/product/display/test_mediabox_hdmi.py',
        'tests/product/networking/links/test_functional_links.py',
    ), runtime='linux'),
    Selection('functional-features', (
        'tests/product/networking/wifi/test_connectivity.py::TestWifiStationTransfer',
        'tests/product/networking/wifi/test_connectivity.py::TestHiddenWifiConnectivity',
    ), runtime='linux'),
    Selection('user-update', ('tests/product/profiles/test_user_update.py',),
              runtime='linux'),
)

CONSOLE_DIAGNOSTICS = (Selection('console-diagnostics', (
    'tests/product/system/test_console.py::test_no_critical_console_faults',)),)

# The Linux job retains the paired MCU observations needed for reboot recovery.
LINUX_QUALIFICATION = TOOLS_PREFLIGHT + INSTALL_CANDIDATE + (MCU_IDENTITY, MCU_UPTIME) + LINUX_RUNTIME + CONSOLE_DIAGNOSTICS
MCU_CHECKS = INSTALL_CANDIDATE + MCU_STANDALONE + MCU_RUNTIME
MCU_QUALIFICATION = MCU_CHECKS + CONSOLE_DIAGNOSTICS
# Run the Linux-online unit command as a separate CI step on the same lease.
# Keep standalone embedded units in their original standalone checkpoint.
MCU_UNITS = tuple(selection for selection in MCU_RUNTIME
                  if selection.tests == (MCU + 'test_embedded_unit_tests',)) + CONSOLE_DIAGNOSTICS
MCU_SYSTEM = tuple(selection for selection in MCU_CHECKS if selection not in MCU_UNITS) + CONSOLE_DIAGNOSTICS
QUALIFICATION = TOOLS_PREFLIGHT + MCU_CHECKS + LINUX_RUNTIME + CONSOLE_DIAGNOSTICS
