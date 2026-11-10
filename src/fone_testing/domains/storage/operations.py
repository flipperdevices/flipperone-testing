"""Storage integrity workloads on the prepared Linux target."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step


class Storage(Component):
    @step('Write a {size_mib} MiB file to UFS and read it back with CRC32C')
    def integrity(self, *, size_mib=128, seconds=60):
        return self.context.dut.workloads._stage('storage', '--size-mib', str(size_mib), '--timeout', str(seconds), timeout=seconds + 30)
