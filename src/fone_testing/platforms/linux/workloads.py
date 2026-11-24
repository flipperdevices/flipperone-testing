"""Shared Linux workload installation, dispatch and diagnostic protocol."""
import json
import os
from pathlib import Path
import shlex
import shutil
import tarfile

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


def command_plan(commands, *, budget=None, monitored=True, max_temp_mc=None, host_verdict=None):
    """The JSON plan ``dut_runner.py launch`` reads on stdin; the one place its shape is built."""
    return {'monitored': monitored, 'budget_seconds': budget, 'max_temp_mc': max_temp_mc,
            'host_verdict': host_verdict, 'commands': [dict(command) for command in commands]}


def lease_fact(stdout):
    """The launcher's stdout lease as a Command step parameter; {} when the reply has none.

    A lease that is "off" leaves the load bounded only by its wall clock, so the report shows it.
    """
    try:
        reply = json.loads(stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}
    lease = reply.get('lease') if isinstance(reply, dict) else None
    if not isinstance(lease, dict):
        return {}
    return {'lease': f"{lease.get('state')} ({lease.get('stdout')})"}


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
            with self.step('Pack the workload tools and the DUT runner'):
                with tarfile.open(archive, 'w:gz') as tar:
                    tar.add(tools_dir, arcname='tools')
                    tar.add(AGENTS_ROOT / 'workloads.py', arcname='dut_runner.py')
            ctx.remote_created = True
            with self.step('Upload and extract the tools on the DUT'):
                ctx.shell.extract(archive, ctx.remote, 'upload-tools', timeout=240)
            with self.step('Verify passwordless sudo on the DUT'):
                ctx.shell.run(['sudo', '-n', 'true'], 'sudo-preflight')
            with self.step('Verify tool checksums and versions on the DUT'):
                ctx.shell.script('cd ' + shlex.quote(ctx.remote + '/tools')
                         + ' && sha256sum -c --quiet SHA256SUMS'
                         + ' && bin/stress-ng --version && bin/fio --version && bin/iperf3 --version',
                         'dut-tools-preflight', timeout=120)
        finally:
            archive.unlink(missing_ok=True)

    def _stage(self, name, *extra, timeout=650, commands=None, budget=None, monitored=True, max_temp_mc=None,
               host_verdict=None):
        """One SSH call: a runner subcommand, or with ``commands`` the plan ``launch`` runs as stage ``name``."""
        ctx = self.context
        argv = ['sudo', '-n', 'env', f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', ctx.remote + '/dut_runner.py', '--output', ctx.remote + '/results']
        label = 'dut-' + name
        if commands is None:
            argv += [name, *extra]
            if name == 'storage-removable':
                argv[2:2] = ['unshare', '--mount', '--propagation', 'private']
            # The report shows the runner's stage; its results directory is in the log.
            response = ctx.shell.run(argv, label, timeout, check=False, shown=['dut_runner.py', name, *extra],
                                     facts=lease_fact)
            value = json_reply(response.stdout, label)
            self._judge(name, response.returncode, value)
            return value
        plan = command_plan(commands, budget=budget, monitored=monitored, max_temp_mc=max_temp_mc,
                            host_verdict=host_verdict)
        # The report shows the tools that run; the launcher is the last wrapper.
        shown = (commands[0]['argv'] if len(commands) == 1
                 else '\n'.join(shlex.join(command['argv']) for command in commands))
        response = ctx.shell.run([*argv, 'launch', name], label, timeout, input=json.dumps(plan).encode(),
                                 check=False, shown=shown, via=['dut_runner.py launch ' + name], facts=lease_fact)
        value = json_reply(response.stdout, label)
        # Each attempted command is its own step with its outcome, also when the stage fails.
        self.replay(value.get('steps'))
        self._judge(name, response.returncode, value)
        return value

    def _judge(self, name, returncode, value):
        """Raise what a stage reply means for the host; a passing stage raises nothing."""
        ctx = self.context
        if ctx.reporting is not None:
            # Only this locally authored runner's structured result is attached.
            # fo prepare/state and UART responses are deliberately excluded, and so is
            # the bulky tool output a plan returns for host parsers.
            ctx.reporting.attach_json('DUT workload result',
                                      {key: item for key, item in value.items() if key != 'output'})
        if value.get('telemetry', {}).get('error'):
            raise LoadMonitoringFailed('Workload monitoring failed: ' + value['telemetry']['error'])
        if (name == 'storage-removable' and returncode == 1
                and value.get('status') == 'missing_removable'):
            raise RemovableStorageUnavailable(value['error'])
        if returncode or value.get('status') != 'pass':
            raise Failure('Workload ' + name + ' failed: ' + value.get('error', 'DUT runner failed'))

    @step('Record the workload baseline')
    def baseline(self):
        return self._stage('baseline', timeout=90)

    @step('Check Linux kernel health after workloads or reboot')
    def health(self, *, expected_boot_id=None):
        args = ('--expected-boot-id', expected_boot_id) if expected_boot_id else ()
        return self._stage('final-check', *args, timeout=90)
