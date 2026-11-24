"""Compute checks executed through the Linux or MCU platform adapters."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from . import parsers


class Compute(Component):
    @step('Run the CPU computation workload')
    def cpu(self, *, seconds=120):
        # Built first: an out-of-bounds run fails before any SSH call.
        command = self.context.dut.tools.stress_ng.cpu(seconds)
        return self.context.dut.workloads._stage('cpu', commands=[command], timeout=seconds + 40)

    @step('Run RAM stress and a complete memory integrity pass')
    def memory(self, *, memory='16M', iterations=1, seconds=60):
        return self.context.dut.workloads._stage('memory', '--memory', memory, '--iterations', str(iterations), '--timeout', str(seconds), timeout=seconds + 30)

    @step('Execute kernel selftest {binary}')
    def selftest(self, binary):
        self.attach('Selected kernel selftest', {'binary': binary})
        return self.context.dut.workloads._stage('selftests', '--selftest-dir', self.context.remote + '/tools/selftests', '--test', binary, timeout=160)

    @step("Read MCU thread stacks")
    def threads(self, checkpoint="before"):
        return self.context.dut.mcu._check("top 0", parsers.threads, checkpoint=checkpoint, timeout=30)

    @step("Read MCU heap accounting")
    def heap(self, checkpoint="before"):
        return self.context.dut.mcu._check("free", parsers.heap, checkpoint=checkpoint)
