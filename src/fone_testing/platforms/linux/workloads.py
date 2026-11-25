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


# The stages a scenario file runs: stage name -> (scenario, action, Scenarios.run options). Every
# other stage is a launch of its tool commands; a domain names the stage, never the scenario.
STAGES = {'baseline': ('health', 'baseline', {}), 'final-check': ('health', 'final-check', {}),
          'storage': ('storage', 'ufs', {'tools_path': True}),
          # A card the stage mounts itself dies with the stage's own mount namespace.
          'storage-removable': ('storage', 'removable', {'tools_path': True, 'private_mount': True}),
          'storage-after-reboot': ('storage', 'after-reboot', {'tools_path': True}),
          'selftests': ('kselftest', 'run', {'tools_path': True})}


def command_plan(commands, *, budget=None, monitored=True, max_temp_mc=None, host_verdict=None):
    """The JSON plan the launcher scenario reads on stdin (with ``output``); the one place its shape is built."""
    return {'monitored': monitored, 'budget_seconds': budget, 'max_temp_mc': max_temp_mc,
            'host_verdict': host_verdict, 'commands': [dict(command) for command in commands]}


def lease_text(envelope):
    """The stage's stdout lease (its envelope's ``diagnostics.lease``) as the report shows it, or None.

    A lease that is "off" leaves the load bounded only by its wall clock, so the report shows it.
    """
    diagnostics = envelope.get('diagnostics')
    lease = diagnostics.get('lease') if isinstance(diagnostics, dict) else None
    return f"{lease.get('state')} ({lease.get('stdout')})" if isinstance(lease, dict) else None


def lease_fact(stdout):
    """``lease_text`` of the reply in ``stdout`` as a Command step parameter; {} without one.

    Read before the parser judges the reply, so any JSON object will do: it never decides a verdict.
    """
    try:
        lease = lease_text(json_reply(stdout, 'lease'))
    except Failure:
        return {}
    return {'lease': lease} if lease else {}


def _shown(commands):
    """The report's command of a launch: the tools that run (the launcher is the last wrapper)."""
    return (commands[0]['argv'] if len(commands) == 1
            else '\n'.join(shlex.join(command['argv']) for command in commands))


def _reply_options(name):
    """How the parser judges stage ``name``'s envelope: today's messages, typed only where the host acts on it.

    A failed load monitor gates every stage; a missing card skips only the removable
    stage, and only at exit 1 (the parser's rule), so any other failure is exactly Failure.
    """
    errors = {'load_monitoring_failed': lambda error: LoadMonitoringFailed('Workload monitoring failed: ' + error)}
    if name == 'storage-removable':
        errors['missing_removable'] = RemovableStorageUnavailable
    # The attachment leaves out the launcher's tool output, which is for host parsers.
    return {'attach': 'DUT workload result', 'failure': 'Workload ' + name + ' failed: {error}', 'errors': errors}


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
        """The launcher's stage value (with ``output`` and ``truncated`` for the host's parser)."""
        try:
            returncode = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Failure(f'{self.label}: no result within {timeout:g} s') from None
        # The reply is the last line; the ready line and the ssh banner before it are never attached.
        scenarios = self.workloads.context.dut.scenarios
        return self.workloads._replied(self.name, lambda: scenarios.reply(
            self.log.read_bytes(), returncode, self.label, **_reply_options(self.name)), lease_step=True)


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

    def _stage(self, name, *, request=None, timeout=650, commands=None, budget=None, monitored=True,
               max_temp_mc=None, host_verdict=None):
        """One SSH call for stage ``name``: its STAGES scenario, or the launcher running ``commands``; its value."""
        ctx = self.context
        label = 'dut-' + name
        if name in STAGES:
            scenario, action, options = STAGES[name]
            request = {**(request or {}), 'output': ctx.remote + '/results'}
            return self._replied(name, lambda: ctx.dut.scenarios.run(
                scenario, action, request, label=label, timeout=timeout, facts=lease_fact, envelope=True,
                **_reply_options(name), **options))
        if commands is None:
            raise ValueError(f'unknown stage {name!r}: neither a stage scenario nor a launch of commands')
        request = {**command_plan(commands, budget=budget, monitored=monitored, max_temp_mc=max_temp_mc,
                                  host_verdict=host_verdict), 'output': ctx.remote + '/results'}
        # Never an outer timeout: it would kill the launcher, which owns its commands' groups and their cleanup.
        # Each attempted command is a step of the envelope, replayed with its outcome also when the stage fails.
        return self._replied(name, lambda: ctx.dut.scenarios.run(
            'launcher', 'launch', request, args=(name,), label=label, timeout=timeout, tools_path=True,
            shown=_shown(commands), facts=lease_fact, envelope=True, **_reply_options(name)))

    def _replied(self, name, call, *, lease_step=False):
        """The stage value of the envelope ``call()`` returns; what the parser raised for it, re-raised.

        Only a stage its guards let run prints a reply, so a reply marks the workspace as
        created, also when it failed. ``lease_step`` shows a background stage's lease as a
        step of its own: its start step closed before the reply existed.
        """
        ctx = self.context
        try:
            envelope = call()
        except Failure as error:
            if getattr(error, 'reply', None) is not None:
                ctx.remote_created = True
                self._lease_step(error.reply, lease_step)
            raise
        ctx.remote_created = True
        self._lease_step(envelope, lease_step)
        value = envelope['value']
        status = value.get('status') if isinstance(value, dict) else None
        if status != 'pass':
            # A device bug: the envelope passed a stage that did not.
            raise Failure(f'Workload {name} failed: the reply passed a stage with status {status!r}')
        return value

    def _lease_step(self, envelope, shown):
        lease = lease_text(envelope) if shown else None
        if lease:
            with self.step('Launcher lease: ' + lease):
                pass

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
            # the same start once more. That start rewrites <label>.log, so the refused start's and
            # the uploads' lines are only report steps; a delivery label of its own would add a
            # command label and a log file.
            if not ctx.dut.scenarios.recover('launcher', status, label, tried, tools_path=True):
                break
        try:
            # Judged like a foreground stage: its failure is the stage's own.
            self._replied(name, lambda: ctx.dut.scenarios.reply(log.read_bytes(), status, label,
                                                                **_reply_options(name)))
        except Failure as error:
            if getattr(error, 'reply', None) is None:
                raise Failure(label + ': the server exited before it was ready') from None
            raise
        raise Failure(label + ': the server exited before it was ready')

    @step('Record the workload baseline')
    def baseline(self):
        return self._stage('baseline', timeout=90)

    @step('Check Linux kernel health after workloads or reboot')
    def health(self, *, expected_boot_id=None):
        return self._stage('final-check', request={'expected_boot_id': expected_boot_id} if expected_boot_id else None,
                           timeout=90)
