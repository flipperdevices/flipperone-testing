"""Ethernet transfer operations on the prepared DUT."""
from contextlib import ExitStack
import json
import time

from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


class Ethernet(Component):
    @step('Exchange Ethernet traffic in the {direction} direction')
    def transfer(self, direction: str, *, seconds: int, streams: int):
        ctx = self.resources
        if direction not in ('forward', 'reverse'):
            raise ValueError('unknown network direction')
        stage = ['network-server', '--bind', ctx.network['address'], '--port', '5207', '--timeout', str(seconds + 40)]
        command = ['sudo', '-n', 'env',
            f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
            'python3', ctx.remote + '/dut_runner.py', '--output', ctx.remote + '/results', *stage]
        with ExitStack() as stack:
            with self.step('Start the iperf3 server on the DUT'):
                server = stack.enter_context(ctx.shell.background(command, 'network-server-' + direction, seconds + 40,
                                                                  shown=['dut_runner.py', *stage]))
                time.sleep(2)
                if server.poll() is not None:
                    raise Failure('iperf3 server exited before the test')
            with self.step(f'Run a {seconds} s {streams}-stream iperf3 transfer from the host: ' + direction):
                args = ['iperf3', '-c', ctx.network['address'], '-p', '5207', '-t', str(seconds),
                        '-J', '--connect-timeout', '10000', '-P', str(streams)]
                if direction == 'reverse':
                    args += ['-R']
                proc = ctx.commands.run(args, 'iperf-' + direction, timeout=seconds + 25, check=False)
                # iperf3 -J prints one JSON document, not a single reply line.
                try:
                    data = json.loads(proc.stdout)
                except ValueError:
                    raise Failure(f'iperf-{direction}: the output is not a JSON document') from None
                write_json(ctx.output / f'iperf-{direction}.json', data)
                self.attach('Ethernet transfer measurements', {'direction': direction, 'measurements': data})
            with self.step('Wait for the iperf3 server on the DUT to finish'):
                server_exit_code = server.wait(timeout=ctx.remaining(20))
        return {'measurements': data, 'exit_code': proc.returncode, 'server_exit_code': server_exit_code}
