"""Ethernet transfer operations on the prepared DUT."""
import json
import time
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.errors import Failure
from .contracts import check_iperf


class Ethernet(Component):
    @step('Verify Ethernet transfer and complete traffic accounting')
    def transfer(self, direction=None):
        ctx = self.context
        directions = ('forward', 'reverse') if direction is None else (direction,)
        if any(value not in ('forward', 'reverse') for value in directions):
            raise ValueError('unknown network direction')
        for direction in directions:
            command = ['sudo', '-n', 'env',
                f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', ctx.remote + '/dut_runner.py', '--output',
                ctx.remote + '/results', 'network-server',
                '--bind', ctx.network['address'], '--port', '5207', '--timeout', '100']
            with ctx.shell.background(command, 'network-server-' + direction, 100) as server:
                time.sleep(2)
                if server.poll() is not None:
                    raise Failure('iperf3 server exited before the test')
                args = ['iperf3', '-c', ctx.network['address'], '-p', '5207', '-t', '60',
                        '-J', '--connect-timeout', '10000', '-P', '2']
                if direction == 'reverse':
                    args += ['-R']
                proc = ctx.commands.run(args, 'iperf-' + direction, timeout=85)
                data = json.loads(proc.stdout)
                write_json(ctx.output / f'iperf-{direction}.json', data)
                self.attach('Ethernet transfer measurements', {'direction': direction, 'measurements': data})
                check_iperf(data, minimum_seconds=59)
                if server.wait(timeout=ctx.remaining(20)):
                    raise Failure('iperf3 server did not complete successfully')
