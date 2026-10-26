"""Composition root for one existing DUT lease."""
from fo_testing.infrastructure.lab.client import Lab
from fo_testing.platforms.linux.client import Hardware, Linux
from fo_testing.platforms.mcu.client import Mcu
from fo_testing.domains.boot.operations import Boot
from fo_testing.platforms.linux.workloads import Workloads
from fo_testing.domains.compute.operations import Compute
from fo_testing.domains.storage.operations import Storage
from fo_testing.domains.power.operations import Power
from fo_testing.domains.firmware.operations import Firmware
from fo_testing.domains.networking.ethernet.operations import Ethernet
from fo_testing.domains.networking.wifi.client import WifiClient


class Dut:
    def __init__(self, context):
        self.lab = Lab(context)
        self.linux = Linux(context)
        self.hardware = Hardware(context)
        self.mcu = Mcu(context)
        self.boot = Boot(context)
        self.workloads = Workloads(context)
        self.compute = Compute(context)
        self.storage = Storage(context)
        self.power = Power(context)
        self.firmware = Firmware(context)
        self.ethernet = Ethernet(context)
        self.wifi = WifiClient(context)
