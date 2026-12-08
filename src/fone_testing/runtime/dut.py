"""Device SDK: independent MCU, Linux and Flipctl clients."""
from fone_testing.infrastructure.lab.client import Lab
from fone_testing.platforms.linux.client import Linux
from fone_testing.platforms.mcu.client import Mcu
from fone_testing.platforms.linux.flipctl import Flipctl
from fone_testing.runtime.resources import DeviceResources


class Dut:
    def __init__(self, resources: DeviceResources, *, console: Lab):
        self.resources = resources
        self.mcu: Mcu = Mcu(console, resources)
        self.linux: Linux = Linux(resources)
        self.flipctl: Flipctl = Flipctl(resources)
