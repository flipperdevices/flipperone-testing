"""Composition root for one existing DUT lease."""
from fone_testing.infrastructure.lab.client import Lab
from fone_testing.platforms.linux.client import Hardware, Linux
from fone_testing.platforms.mcu.client import Mcu
from fone_testing.domains.boot.operations import Boot
from fone_testing.platforms.linux.workloads import Workloads
from fone_testing.platforms.linux.tools import Tools
from fone_testing.platforms.linux.scenarios import Scenarios
from fone_testing.domains.compute.operations import Compute
from fone_testing.domains.storage.operations import Storage
from fone_testing.domains.power.operations import Power
from fone_testing.domains.firmware.operations import Firmware
from fone_testing.domains.networking.ethernet.operations import Ethernet
from fone_testing.domains.networking.wifi.client import WifiClient
from fone_testing.domains.profiles.operations import Profiles


class Dut:
    def __init__(self, context):
        self.lab = Lab(context)
        self.linux = Linux(context)
        self.hardware = Hardware(context)
        self.mcu = Mcu(context)
        self.boot = Boot(context)
        self.workloads = Workloads(context)
        self.tools = Tools(context)
        self.scenarios = Scenarios(context)
        self.compute = Compute(context)
        self.storage = Storage(context)
        self.power = Power(context)
        self.firmware = Firmware(context)
        self.ethernet = Ethernet(context)
        self.wifi = WifiClient(context)
        self.profiles = Profiles(context)
