"""Shared Linux workload installation, dispatch and diagnostic protocol."""
from contextlib import contextmanager
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import time

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from fone_testing.runtime.steps import step


# The stages a scenario file runs: stage name -> (scenario, action, Scenarios.run options). The
# rest still start the runner; a domain names the stage, never the scenario.
STAGES = {'baseline': ('health', 'baseline', {}), 'final-check': ('health', 'final-check', {}),
          'storage': ('storage', 'ufs', {'tools_path': True}),
          # A card the stage mounts itself dies with the stage's own mount namespace.
          'storage-removable': ('storage', 'removable', {'tools_path': True, 'private_mount': True}),
          'storage-after-reboot': ('storage', 'after-reboot', {'tools_path': True})}


def command_plan(commands, *, budget=None, monitored=True, max_temp_mc=None, host_verdict=None):
    """The JSON plan the launcher scenario reads on stdin (with ``output``); the one place its shape is built."""
    return {'monitored': monitored, 'budget_seconds': budget, 'max_temp_mc': max_temp_mc,
            'host_verdict': host_verdict, 'commands': [dict(command) for command in commands]}


def lease_text(reply):
    """The launcher's stdout lease as the report shows it, or None when the reply has none.

    A lease that is "off" leaves the load bounded only by its wall clock, so the report shows it.
    """
    lease = reply.get('lease')
    return f"{lease.get('state')} ({lease.get('stdout')})" if isinstance(lease, dict) else None


def lease_fact(stdout):
    """``lease_text`` of the reply in ``stdout`` as a Command step parameter; {} without one."""
    try:
        lease = lease_text(json_reply(stdout, 'lease'))
    except Failure:
        return {}
    return {'lease': lease} if lease else {}


def _shown(commands):
    """The report's command of a launch: the tools that run (the launcher is the last wrapper)."""
    return (commands[0]['argv'] if len(commands) == 1
            else '\n'.join(shlex.join(command['argv']) for command in commands))


# How long a background server may take to listen, seen from the host. Bench B15: 0.69-0.82 s
# from the host; the bundle check of the guard runs first and is part of this wait.
READY_SECONDS = 10


def _is_ready(line):
    try:
        value = json.loads(line)
    except ValueError:
        return False
    return isinstance(value, dict) and value.get('event') == 'ready'


def _wait_ready(process, log, label, seconds):
    """None once the launcher printed its ready line; the exit status when it ended first.

    The log is read after the status: a launcher that printed the line and then exited
    counts as ready, and its reply follows in the same log.
    """
    deadline = time.monotonic() + seconds
    while True:
        status = process.poll()
        if any(_is_ready(line) for line in log.read_bytes().splitlines()):
            return None
        if status is not None:
            return status
        if time.monotonic() >= deadline:
            raise Failure(f'{label}: not ready within {seconds:g} s')
        time.sleep(0.1)


class ServerStage:
    """A background stage that is ready; ``result`` waits for its launcher's reply and judges it."""

    def __init__(self, workloads, name, label, process, log):
        self.workloads, self.name, self.label, self.process, self.log = workloads, name, label, process, log

    def result(self, timeout):
        try:
            returncode = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failure(f'{self.label}: no result within {timeout:g} s') from None
        # The reply is the last line; the ready line and the ssh banner before it are never attached.
        value = json_reply(self.log.read_bytes(), self.label)
        # Each attempted command is its own step with its outcome, also when the stage fails.
        self.workloads.replay(value.get('steps'))
        lease = lease_text(value)
        if lease:
            # The start step closed before the reply existed, so the lease is a step of its own.
            with self.workloads.step('Launcher lease: ' + lease):
                pass
        self.workloads._judge(self.name, returncode, value)
        return value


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
        # The explicit preparation step; a tool launch delivers the same way when it finds no bundle.
        self.validate_bundle(revision)
        self.context.dut.tools.ensure()

    def _runner(self):
        """The DUT runner as ``sudo`` starts it, with the bundle's tools first on PATH."""
        ctx = self.context
        return ['env', f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', ctx.remote + '/dut_runner.py', '--output', ctx.remote + '/results']

    def _stage(self, name, *extra, request=None, timeout=650, commands=None, budget=None, monitored=True,
               max_temp_mc=None, host_verdict=None):
        """One SSH call for stage ``name``: its STAGES scenario, the runner, or the launcher running ``commands``."""
        ctx = self.context
        label = 'dut-' + name
        if name in STAGES:
            scenario, action, options = STAGES[name]
            request = {**(request or {}), 'output': ctx.remote + '/results'}
            code, value = ctx.dut.scenarios.run(scenario, action, request, label=label, timeout=timeout,
                                                facts=lease_fact, **options)
            # Only the scenario its guard let run prints a reply.
            ctx.remote_created = True
            self.replay(value.get('steps'))
            self._judge(name, code, value)
            return value
        if commands is None:
            argv = ['sudo', '-n', *self._runner(), name, *extra]
            # The report shows the runner's stage; its results directory is in the log.
            response = ctx.shell.run(argv, label, timeout, check=False, shown=['dut_runner.py', name, *extra],
                                     facts=lease_fact)
            value = json_reply(response.stdout, label)
            self._judge(name, response.returncode, value)
            return value
        request = {**command_plan(commands, budget=budget, monitored=monitored, max_temp_mc=max_temp_mc,
                                  host_verdict=host_verdict), 'output': ctx.remote + '/results'}
        # Never an outer timeout: it would kill the launcher, which owns its commands' groups and their cleanup.
        code, value = ctx.dut.scenarios.run('launcher', 'launch', request, args=(name,), label=label,
                                            timeout=timeout, tools_path=True, shown=_shown(commands),
                                            facts=lease_fact)
        # Only the launcher both guards let run prints a reply.
        ctx.remote_created = True
        # Each attempted command is its own step with its outcome, also when the stage fails.
        self.replay(value.get('steps'))
        self._judge(name, code, value)
        return value

    @contextmanager
    def _background(self, name, commands, *, label, timeout, host_verdict=None):
        """Start stage ``name`` in the background; yields a ServerStage once its launcher says it is ready.

        The launcher scenario starts behind the same two guards as ``_stage``, its plan on
        stdin. Leaving the context ends the local ssh; the launcher's lease then stops the
        device side.
        """
        ctx = self.context
        plan = json.dumps({**command_plan(commands, host_verdict=host_verdict),
                           'output': ctx.remote + '/results'}).encode()
        argv, shown, via = ctx.dut.scenarios.command('launcher', 'launch', args=(name,), tools_path=True,
                                                     shown=_shown(commands))
        log = ctx.output / (label + '.log')
        tried = set()
        while True:
            with ctx.shell.background(argv, label, timeout, input=plan, shown=shown, via=via) as process:
                status = _wait_ready(process, log, label, READY_SECONDS)
                if status is None:
                    # Only the launcher both guards let run prints a ready line.
                    ctx.remote_created = True
                    yield ServerStage(self, name, label, process, log)
                    return
            # A guard's refusal before the launcher started: deliver under the stage's label, then
            # the same start once more (it rewrites <label>.log).
            if not ctx.dut.scenarios.recover('launcher', status, label, tried, tools_path=True):
                break
        try:
            value = json_reply(log.read_bytes(), label)
        except Failure:
            raise Failure(label + ': the server exited before it was ready') from None
        # Only the launcher both guards let run prints a reply; judge it like a foreground stage.
        ctx.remote_created = True
        self.replay(value.get('steps'))
        self._judge(name, status, value)
        raise Failure(label + ': the server exited before it was ready')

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
        return self._stage('final-check', request={'expected_boot_id': expected_boot_id} if expected_boot_id else None,
                           timeout=90)
