"""Qualification selections; test bodies and product metadata belong to domains."""
from fone_testing.execution.profiles import Selection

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
    'test_thread_stack_headroom', 'test_power_readings_within_limits', 'test_cpu_control_apps_registered',
)) + ('tests/product/controls/test_mcu_haptic.py::TestMcuHaptic',)
INSTALL = 'tests/product/firmware/test_installation.py::'
COMPUTE = 'tests/product/compute/'
BOOT = 'tests/product/boot/test_recovery.py::'
TOOLS = 'tests/support/test_workloads.py::'
RUNTIME = 'tests/support/test_runtime_state.py::'

QUALIFICATION = (
    Selection('tools-preflight', (TOOLS + 'test_tool_bundle_matches_selected_kernel',),
              provides=('workload-bundle',)),
    Selection('install-candidate', (INSTALL + 'TestCandidateInstallation',),
              provides=('candidate-installed',)),
    Selection('install-candidate', (INSTALL + 'TestMcuImageWrite',),
              requires=('candidate-installed',), provides=('mcu-written',)),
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
    Selection('mcu-standalone', ('tests/product/power/test_mcu_standalone.py::TestMcuPowerBus',), 'mcu-standalone',
              requires=('mcu-standalone-ready',)),
    # Restart Linux even when standalone preparation or an MCU check failed.
    Selection('mcu-standalone', (RUNTIME + 'test_linux_returns_after_mcu_standalone',),
              requires=('candidate-installed',), provides=('linux-online',)),
    Selection('mcu-runtime', (MCU + 'test_prepared_mcu_identity',), 'mcu-before',
              requires=('mcu-written', 'linux-online'), provides=('candidate-ready',)),
    Selection('mcu-runtime', (MCU + 'test_mcu_runtime',), 'mcu-before',
              requires=('candidate-ready',)),
    Selection('mcu-runtime', ('tests/support/test_mcu.py::test_mcu_uptime_baseline',), 'mcu-before',
              requires=('candidate-ready',), provides=('mcu-uptime',)),
    Selection('mcu-runtime', (MCU + 'test_embedded_unit_tests',), 'mcu-before',
              requires=('candidate-ready',)),
    Selection('mcu-runtime', MCU_DIAGNOSTICS, 'mcu-before', requires=('candidate-ready',)),
    Selection('smoke-and-tools', ('tests/product/firmware/test_identity.py::test_prepared_linux_identity',), 'before',
              requires=('candidate-ready', 'linux-online'), provides=('linux-baseline',)),
    Selection('smoke-and-tools', DEVICES, 'before', requires=('linux-baseline', 'linux-online')),
    Selection('smoke-and-tools', (TOOLS + 'test_workload_tools_and_baseline',),
              requires=('linux-baseline', 'linux-online', 'workload-bundle'),
              provides=('workload-baseline', 'workloads-safe')),
    Selection('cpu-stress', (COMPUTE + 'test_workloads.py::TestCpuWorkload',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('memory-integrity', (COMPUTE + 'test_workloads.py::TestMemoryWorkload',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
    Selection('ufs-file-integrity', ('tests/product/storage/test_integrity.py::TestStorageIntegrity',),
              requires=('workload-baseline', 'workloads-safe', 'linux-online')),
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
        'tests/product/networking/links/test_functional_links.py',
    ), requires=('linux-online',)),
    Selection('functional-features', (
        'tests/product/networking/wifi/test_connectivity.py::TestHiddenWifiConnectivity',
    ), requires=('linux-online', 'wifi-control')),
)
