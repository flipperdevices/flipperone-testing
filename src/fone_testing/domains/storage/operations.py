"""Storage integrity workloads on the prepared Linux target."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step


class Storage(Component):
    @step('Run the UFS file write and CRC32C readback workload')
    def integrity(self, *, size_mib=128, seconds=60):
        return self.context.dut.workloads._stage('storage', '--size-mib', str(size_mib), '--timeout', str(seconds), timeout=seconds + 30)
