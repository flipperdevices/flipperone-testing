"""Composition of domain checks for the whole-device qualification."""
from tests.product.audio.test_initialization import TestAudioInitialization as AudioChecks
from tests.product.firmware.test_initialization import TestFirmwareInitialization as FirmwareChecks
from tests.product.networking.ethernet.test_initialization import TestEthernetInitialization as EthernetChecks
from tests.product.networking.wifi.test_initialization import TestWifiInitialization as WifiInitializationChecks
from tests.product.networking.bluetooth.test_initialization import TestBluetoothInitialization as BluetoothChecks
from tests.product.display.test_initialization import TestDisplayInitialization as DisplayChecks
from tests.product.compute.test_initialization import TestComputeInitialization as ComputeChecks
from tests.product.controls.test_initialization import TestControlsInitialization as ControlsChecks
from tests.product.boot.test_initialization import TestClockInitialization as ClockChecks
from tests.product.storage.test_initialization import TestStorageInitialization as StorageChecks


class LinuxDevices(
    AudioChecks,
    FirmwareChecks,
    EthernetChecks,
    WifiInitializationChecks,
    BluetoothChecks,
    DisplayChecks,
    ComputeChecks,
    ControlsChecks,
    ClockChecks,
    StorageChecks,
):
    """Linux initialization tests reused at qualification checkpoints."""
