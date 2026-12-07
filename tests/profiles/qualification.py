"""Qualification selections; test bodies and product metadata belong to domains."""
from fone_testing.execution.profiles import REMOVABLE_STORAGE_PHASE, Selection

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
    Selection(REMOVABLE_STORAGE_PHASE, ('tests/product/storage/test_integrity.py::TestRemovableStorageIntegrity',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
)
TOOLS = 'tests/support/test_workloads.py::'
RUNTIME = 'tests/support/test_runtime_state.py::'

TOOLS_PREFLIGHT = (
    Selection('tools-preflight', (TOOLS + 'test_tool_bundle_matches_selected_kernel',),
              provides=('workload-bundle',)),
)
INSTALL_CANDIDATE = (
    Selection('install-candidate', (INSTALL + 'TestCandidateInstallation',),
              provides=('candidate-installed',)),
    Selection('install-candidate', (INSTALL + 'TestMcuImageWrite',),
              requires=('candidate-installed',), provides=('mcu-written',)),
)
MCU_STANDALONE = (
    Selection('mcu-standalone', (RUNTIME + 'test_mcu_standalone_is_ready',), 'mcu-standalone',
              requires=('mcu-written',), provides=('mcu-standalone-ready',)),
    Selection('mcu-standalone', (MCU + 'test_prepared_mcu_identity',), 'mcu-standalone',
              requires=('mcu-standalone-ready',)),
    Selection('mcu-standalone', (MCU + 'test_mcu_runtime',), 'mcu-standalone',
              requires=('mcu-standalone-ready',)),
    Selection('mcu-standalone', (MCU + 'test_embedded_unit_tests',), 'mcu-standalone',
              requires=('mcu-standalone-ready',)),
    Selection('mcu-standalone', (MCU + 'test_uptime_continuity',), 'mcu-standalone',
              requires=('mcu-standalone-ready',)),
    Selection('mcu-standalone', MCU_DIAGNOSTICS, 'mcu-standalone', requires=('mcu-standalone-ready',)),
    # Linux is stopped, so the MCU alone drives the shared power bus.
    Selection('mcu-standalone', MCU_POWER, 'mcu-standalone', requires=('mcu-standalone-ready',)),
    # Restart Linux even when standalone preparation or an MCU check failed.
    Selection('mcu-standalone', (RUNTIME + 'test_linux_returns_after_mcu_standalone',),
              requires=('candidate-installed',), provides=('linux-online',)),
)
MCU_IDENTITY = Selection('mcu-runtime', (MCU + 'test_prepared_mcu_identity',), 'mcu-before',
                         requires=('mcu-written', 'linux-online'), provides=('candidate-ready',))
MCU_UPTIME = Selection('mcu-runtime', ('tests/support/test_mcu.py::test_mcu_uptime_baseline',), 'mcu-before',
                       requires=('candidate-ready',), provides=('mcu-uptime',))
MCU_RUNTIME = (
    MCU_IDENTITY,
    Selection('mcu-runtime', ('tests/product/firmware/test_identity.py::test_prepared_linux_identity',),
              'mcu-before', requires=('mcu-written', 'linux-online')),
    Selection('mcu-runtime', ('tests/product/controls/test_mcu_interconnect.py::TestMcuInterconnect',),
              'mcu-before', requires=('mcu-written', 'linux-online')),
    Selection('mcu-runtime', (MCU + 'test_mcu_runtime',), 'mcu-before',
              requires=('candidate-ready',)),
    MCU_UPTIME,
    Selection('mcu-runtime', (MCU + 'test_embedded_unit_tests',), 'mcu-before',
              requires=('candidate-ready',)),
    Selection('mcu-runtime', MCU_DIAGNOSTICS, 'mcu-before', requires=('candidate-ready',)),
)
LINUX_RUNTIME = (
    Selection('smoke-and-tools', ('tests/product/firmware/test_identity.py::test_prepared_linux_identity',), 'before',
              requires=('candidate-ready', 'linux-online'), provides=('linux-baseline',)),
    Selection('smoke-and-tools', DEVICES, 'before', requires=('linux-baseline', 'linux-online')),
    Selection('smoke-and-tools', (
        'tests/product/compute/test_baseline.py',
        'tests/product/power/test_baseline.py',
        'tests/product/system/test_baseline.py',
    ), 'before', requires=('linux-baseline', 'linux-online')),
    Selection('smoke-and-tools', (TOOLS + 'test_workload_tools_and_baseline',),
              requires=('linux-baseline', 'linux-online', 'workload-bundle'),
              provides=('workload-baseline', 'workloads-safe')),
    Selection('cpu-stress', (COMPUTE + 'test_workloads.py::TestCpuWorkload',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('memory-integrity', (COMPUTE + 'test_workloads.py::TestMemoryWorkload',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('ufs-file-integrity', (STORAGE + 'test_ufs_file_write_and_crc32c_read',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    *REMOVABLE_STORAGE,
    Selection('ethernet-bidirectional', ('tests/product/networking/ethernet/test_traffic.py::TestEthernetTraffic',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('wifi-connectivity', ('tests/product/networking/wifi/test_connectivity.py::TestWifiConnectivity',),
              requires=('linux-baseline', 'linux-online', 'wifi-control')),
    Selection('kernel-selftests', (COMPUTE + 'test_selftests.py::TestKernelSelftests',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('post-stress-health', (COMPUTE + 'test_health.py::TestKernelHealthAfterLoad',),
              requires=('workload-baseline', 'linux-online')),
    Selection('post-stress-health', (BOOT + 'TestLinuxBootContinuity',),
              requires=('linux-baseline', 'linux-online')),
    Selection('post-stress-health', DEVICES, 'after-stress', requires=('linux-baseline', 'linux-online')),
    Selection('planned-reboot', (BOOT + 'TestLinuxRebootRecovery',),
              requires=('candidate-ready', 'linux-online'), provides=('linux-rebooted',)),
    Selection('planned-reboot', (STORAGE + 'test_ufs_file_persists_after_reboot',), 'after-reboot',
              requires=('linux-rebooted', 'linux-online')),
    Selection('planned-reboot', (COMPUTE + 'test_health.py::TestKernelHealthAfterReboot',),
              requires=('linux-rebooted', 'workload-baseline', 'linux-online')),
    Selection('planned-reboot', DEVICES, 'after-reboot', requires=('linux-rebooted', 'linux-online')),
    Selection('planned-reboot', ('tests/product/system/test_usb.py::TestUsbRecovery',),
              requires=('linux-online',)),
    Selection('mcu-after-reboot', (MCU + 'test_mcu_runtime',), 'mcu-after-reboot',
              requires=('candidate-ready', 'linux-rebooted')),
    Selection('mcu-after-reboot', (MCU + 'test_prepared_mcu_identity',), 'mcu-after-reboot',
              requires=('candidate-ready', 'linux-rebooted')),
    Selection('mcu-after-reboot', (MCU + 'test_uptime_continuity',), 'mcu-after-reboot',
              requires=('candidate-ready', 'linux-rebooted', 'mcu-uptime')),
    Selection('mcu-after-reboot', MCU_DIAGNOSTICS, 'mcu-after-reboot',
              requires=('candidate-ready', 'linux-rebooted')),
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
    ), requires=('linux-online',)),
    Selection('functional-features', (
        'tests/product/networking/wifi/test_connectivity.py::TestWifiStationTransfer',
        'tests/product/networking/wifi/test_connectivity.py::TestHiddenWifiConnectivity',
    ), requires=('linux-online', 'wifi-control')),
    Selection('user-update', ('tests/product/profiles/test_user_update.py',), requires=('linux-online',)),
)

# The Linux job retains the paired MCU observations needed for reboot recovery.
LINUX_INSTALL = (
    Selection('install-candidate', (INSTALL + 'TestCandidateInstallation',),
              provides=('candidate-installed', 'linux-online')),
    INSTALL_CANDIDATE[1],
)
LINUX_QUALIFICATION = TOOLS_PREFLIGHT + LINUX_INSTALL + (MCU_IDENTITY, MCU_UPTIME) + LINUX_RUNTIME
MCU_QUALIFICATION = INSTALL_CANDIDATE + MCU_STANDALONE + MCU_RUNTIME
# Run the Linux-online unit command as a separate CI step on the same lease.
# Keep standalone embedded units in their original standalone checkpoint.
MCU_UNITS = tuple(selection for selection in MCU_RUNTIME
                  if selection.tests == (MCU + 'test_embedded_unit_tests',))
MCU_SYSTEM = tuple(selection for selection in MCU_QUALIFICATION if selection not in MCU_UNITS)
QUALIFICATION = TOOLS_PREFLIGHT + MCU_QUALIFICATION + LINUX_RUNTIME
