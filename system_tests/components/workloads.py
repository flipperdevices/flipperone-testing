"""Workload and Ethernet components; tests express their intent, not commands."""
from pathlib import Path
import json
import shlex
import time

from reporting.steps import step
from system_tests.component import Component
from system_tests.artifacts import read_json, write_json
from system_tests.errors import Failure, LoadMonitoringFailed
import os
import tarfile
import shutil
from system_tests.contracts import check_iperf

class Workloads(Component):
    @step('Verify the workload bundle and kernel revision')
    def validate_bundle(self, revision):
        ctx = self.context
        tools_dir = Path(ctx.args.tools_dir).resolve()
        tools_manifest = read_json(tools_dir / 'manifest.json')
        if tools_manifest.get('kernel_revision') != revision:
            raise Failure('prepared selftests do not match selected kernel revision; rebuild nightly tools')
        shutil.copyfile(tools_dir / 'manifest.json', ctx.output / 'tools-manifest.json')
        # The build creates this checksum list for the complete staged runtime.
        ctx.commands.run(['sha256sum', '-c', 'SHA256SUMS'], 'tools-checksums', cwd=tools_dir, timeout=120)
        return tools_dir

    @step('Install verified workload tools on Linux')
    def install(self, revision):
        ctx = self.context
        tools_dir = self.validate_bundle(revision)
        archive = Path(os.getenv('RUNNER_TEMP', '/tmp')) / ('nightly-tools-' + ctx.run_id + '.tar.gz')
        try:
            with tarfile.open(archive, 'w:gz') as tar:
                tar.add(tools_dir, arcname='tools')
                tar.add(Path(__file__).resolve().parents[2] / 'nightly/dut_runner.py', arcname='dut_runner.py')
            ctx.remote_created = True
            ctx.dut._shell.extract(archive, ctx.remote, 'upload-tools', timeout=240)
            ctx.dut._shell.run(['sudo', '-n', 'true'], 'sudo-preflight')
            ctx.dut._shell.script('cd ' + shlex.quote(ctx.remote + '/tools')
                     + ' && sha256sum -c --quiet SHA256SUMS'
                     + ' && bin/stress-ng --version && bin/fio --version && bin/iperf3 --version',
                     'dut-tools-preflight', timeout=120)
        finally:
            archive.unlink(missing_ok=True)

    def _stage(self, name, *extra, timeout=650):
        ctx = self.context
        argv = ['sudo', '-n', 'env', f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', ctx.remote + '/dut_runner.py', '--output', ctx.remote + '/results', name, *extra]
        response = ctx.dut._shell.run(argv, 'dut-' + name, timeout, check=False)
        value = json.loads(response.stdout.decode().strip().splitlines()[-1])
        if ctx.reporting is not None:
            # Only this locally authored runner's structured result is attached.
            # fo prepare/state and UART responses are deliberately excluded.
            ctx.reporting.attach_json('DUT workload result', value)
        if value.get('telemetry', {}).get('error'):
            raise LoadMonitoringFailed('Workload monitoring failed: ' + value['telemetry']['error'])
        if response.returncode or value.get('status') != 'pass':
            raise Failure('Workload ' + name + ' failed: ' + value.get('error', 'DUT runner failed'))
        return value

    @step('Record the workload baseline')
    def baseline(self):
        return self._stage('baseline', timeout=90)

    @step('Run the CPU computation workload')
    def cpu(self, *, seconds=120):
        return self._stage('cpu', '--seconds', str(seconds), timeout=seconds + 40)

    @step('Run RAM stress and a complete memory integrity pass')
    def memory(self, *, memory='16M', iterations=1, seconds=60):
        return self._stage('memory', '--memory', memory, '--iterations', str(iterations), '--timeout', str(seconds), timeout=seconds + 30)

    @step('Run the UFS file write and CRC32C readback workload')
    def storage(self, *, size_mib=128, seconds=60):
        return self._stage('storage', '--size-mib', str(size_mib), '--timeout', str(seconds), timeout=seconds + 30)

    @step('Execute the selected kernel selftest')
    def selftest(self, binary):
        self.attach('Selected kernel selftest', {'binary': binary})
        return self._stage('selftests', '--selftest-dir', self.context.remote + '/tools/selftests', '--test', binary, timeout=160)

    @step('Check Linux kernel health after workloads or reboot')
    def health(self, *, expected_boot_id=None):
        args = ('--expected-boot-id', expected_boot_id) if expected_boot_id else ()
        return self._stage('final-check', *args, timeout=90)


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
            with ctx.dut._shell.background(command, 'network-server-' + direction, 100) as server:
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
