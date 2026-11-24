"""Ethernet transfer operations on the prepared DUT."""
from contextlib import ExitStack
import json

from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step
from .contracts import check_iperf, check_server


class Ethernet(Component):
    @step('Verify Ethernet transfer and complete traffic accounting')
    def transfer(self, direction=None):
        ctx = self.context
        directions = ('forward', 'reverse') if direction is None else (direction,)
        if any(value not in ('forward', 'reverse') for value in directions):
            raise ValueError('unknown network direction')
        for direction in directions:
            # A one-off server serves exactly one client: each direction starts its own.
            command = ctx.dut.tools.iperf3.server(ctx.network['address'], port=5207, seconds=100)
            with ExitStack() as stack:
                with self.step('Start the iperf3 server on the DUT'):
                    # Returns once the server listens; leaving the stack ends it.
                    server = stack.enter_context(ctx.dut.workloads._background(
                        'network-server', [command], label='network-server-' + direction, timeout=100,
                        host_verdict='iperf3-server'))
                with self.step('Run a 60 s two-stream iperf3 transfer from the host: ' + direction):
                    args = ['iperf3', '-c', ctx.network['address'], '-p', '5207', '-t', '60',
                            '-J', '--connect-timeout', '10000', '-P', '2']
                    if direction == 'reverse':
                        args += ['-R']
                    proc = ctx.commands.run(args, 'iperf-' + direction, timeout=85)
                    # iperf3 -J prints one JSON document, not a single reply line.
                    try:
                        data = json.loads(proc.stdout)
                    except ValueError:
                        raise Failure(f'iperf-{direction}: the output is not a JSON document') from None
                    write_json(ctx.output / f'iperf-{direction}.json', data)
                    self.attach('Ethernet transfer measurements', {'direction': direction, 'measurements': data})
                with self.step('Verify both ends counted traffic over the complete interval'):
                    check_iperf(data, minimum_seconds=59)
                with self.step('Wait for the iperf3 server on the DUT to finish successfully'):
                    check_server(server.result(ctx.remaining(20)))
