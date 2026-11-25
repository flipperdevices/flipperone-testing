"""Compute checks executed through the Linux or MCU platform adapters."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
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
        if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 60:
            raise ValueError('memory stage budget is bounded to 1-60 seconds')
        # Built first: an out-of-bounds run fails before any SSH call. One stage, one
        # budget: the vm load and the integrity pass share the 60 s.
        tools = self.context.dut.tools
        commands = [tools.stress_ng.vm(), tools.memtester.check(memory, iterations)]
        reply = self.context.dut.workloads._stage('memory', commands=commands, budget=seconds,
                                                  host_verdict='memtester', timeout=seconds + 30)
        with self.step('Verify the complete memtester pass on the host'):
            if reply.get('truncated'):
                raise Failure('memtester output was truncated on the DUT; the pass cannot be verified')
            # Host result only: the stage file on the DUT keeps host_verdict instead.
            reply['integrity'] = parsers.memtester(reply.get('output', {}).get('memory.log'), 16 * 1024 * 1024)
        return reply

    @step('Execute kernel selftest {binary}')
    def selftest(self, binary):
        self.attach('Selected kernel selftest', {'binary': binary})
        request = {'selftest_dir': self.context.remote + '/tools/selftests', 'test': binary}
        return self.context.dut.workloads._stage('selftests', request=request, timeout=160)

    @step("Read MCU thread stacks")
    def threads(self, checkpoint="before"):
        return self.context.dut.mcu._check("top 0", parsers.threads, checkpoint=checkpoint, timeout=30)

    @step("Read MCU heap accounting")
    def heap(self, checkpoint="before"):
        return self.context.dut.mcu._check("free", parsers.heap, checkpoint=checkpoint)
