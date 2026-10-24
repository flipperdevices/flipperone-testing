"""Composition root for the components of one already leased DUT."""
from .components.lab import Lab
from .components.linux import Hardware, Linux
from .components.mcu import Mcu
from .components.workloads import Ethernet, Workloads
from .transport import Ssh
from .wifi.client import WifiClient


class Dut:
    def __init__(self, context):
        self._shell = Ssh(context)
        self.lab = Lab(context)
        self.linux = Linux(context)
        self.hardware = Hardware(context)
        self.mcu = Mcu(context)
        self.workloads = Workloads(context)
        self.ethernet = Ethernet(context)
        self.wifi = WifiClient(context)
