"""Run coordinator: device assembly is separate from connection resources."""
from fone_testing.runtime.resources import DeviceResources
from fone_testing.runtime.dut import Dut
from fone_testing.infrastructure.lab.client import Lab


class RunContext:
    def __init__(self, args):
        self.args = args
        self.resources: DeviceResources = DeviceResources(
            output=args.output, timeout_seconds=args.timeout_seconds, started_at=args.started_at)
        self.lab: Lab = Lab(self.resources)
        self.dut: Dut = Dut(self.resources, console=self.lab)
