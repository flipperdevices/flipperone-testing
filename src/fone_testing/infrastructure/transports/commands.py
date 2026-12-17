"""Bounded command execution and SSH framing, below semantic components."""
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from fone_testing.runtime.resources import DeviceResources

from contextlib import contextmanager
import hashlib
import ipaddress
import itertools
import json
import math
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import threading
import time

from .processes import run as run_process, spawn, stop, alive

from fone_testing.reporting.evidence.redaction import scrub_json, scrub_text
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, McuCrashed, require_available

SSH_USERNAME = re.compile(r'[a-z_][a-z0-9_-]*')


def check_connection(argv, returncode):
    if returncode == 255 and argv[0] in ('ssh', 'sshpass'):
        raise ConnectionLost('DUT SSH connection failed (exit 255); see sanitized command evidence')


def safe_output(value, secrets=()):
    try:
        value = (json.dumps(scrub_json(json.loads(value)), indent=2) + '\n').encode()
    except (ValueError, UnicodeDecodeError):
        pass
    return scrub_text(value.decode(errors='replace'), secrets).encode()


def brief(part):
    """An argument as the report shows it: an embedded agent script is named, not repeated.

    The same script travels with every call of its agent; whole copies of it made the
    standalone report outgrow its size limit. The command log keeps the full text.
    """
    text = str(part)
    if len(text) <= 2048:
        return part
    digest = hashlib.sha256(text.encode(errors='replace')).hexdigest()[:16]
    return f'{text[:160]}… [{len(text)} characters, sha256 {digest}]'


def unwrap(argv, script=None):
    """Split a DUT argv into what runs and how it is launched, for the report.

    Only the fixed launch prefixes this package builds as argv lists are
    recognised; anything else is shown as it is. ``script`` names the source
    of a ``python3 -c``, which would otherwise be shown instead of its name.
    """
    argv, via = list(argv), []
    while argv:
        if argv[:2] == ['sudo', '-n']:
            via.append('sudo')
            argv = argv[2:]
        elif argv[0] == 'env' and len(argv) > 2 and '=' in argv[1]:
            names = []
            argv = argv[1:]
            while len(argv) > 1 and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', argv[0], re.S):
                names.append(argv.pop(0).partition('=')[0])
            via.append('env ' + ' '.join(names))
        elif argv[:4] == ['unshare', '--mount', '--propagation', 'private'] and len(argv) > 4:
            via.append('unshare --mount')
            argv = argv[4:]
        elif argv[0] == 'timeout':
            index = 1
            while index < len(argv) and argv[index].startswith('--kill-after='):
                index += 1
            if index + 1 >= len(argv):
                break
            via.append('timeout ' + argv[index] + 's')
            argv = argv[index + 1:]
        elif argv[0] == 'systemd-run':
            options = list(itertools.takewhile(lambda part: part.startswith('-'), argv[1:]))
            if len(options) + 1 >= len(argv):
                break
            # A delayed unit has not run when the command returns; say so.
            delay = [option for option in options if option.startswith('--on-active=')]
            via.append(' '.join(['systemd-run', *delay]))
            argv = argv[len(options) + 1:]
        elif argv[0] == 'python3' and len(argv) > 1:
            index = 2 if argv[1] == '-B' else 1
            if argv[index:index + 1] == ['-c'] and script and len(argv) > index + 1:
                via.append('python3 -c')
                argv = [script, *argv[index + 2:]]
            elif index < len(argv) and not argv[index].startswith('-'):
                via.append('python3')
                argv = [PurePosixPath(argv[index]).name, *argv[index + 1:]]
            break
        else:
            break
    return argv, via


class Commands:
    def __init__(self, resources: DeviceResources):
        self.resources = resources

    @contextmanager
    def record(self, argv, label, timeout, *, title='Command ', shown=None, via=(), purpose='operation'):
        """Show the command as a step with parameters; its log keeps the output.

        ``shown`` is what runs by meaning (an argv or text) when ``argv`` wraps
        it, and ``via`` names the wrappers, outermost first. Yields
        ``add(name, value)`` for facts known when it ends. Steps, not attachment
        files: the run's evidence archive limits its file count.
        """
        ctx = self.resources
        require_available(ctx, purpose=purpose)
        if purpose == 'cleanup' and (not isinstance(timeout, (int, float))
                                      or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError('Cleanup requires a positive finite command timeout')
        if ctx.reporting is None:
            yield lambda name, value: None
            return
        for secret in ctx.secrets:
            ctx.reporting.register_secret(secret)
        shown = argv if shown is None else shown
        # Mask each part before quoting or shortening can split a secret.
        parts = [shown] if isinstance(shown, str) else list(shown)
        parts = [str(brief(scrub_text(str(part), ctx.secrets))) for part in parts]
        command = parts[0] if isinstance(shown, str) else shlex.join(parts)
        parameters = {'command': command}
        if via:
            parameters['via'] = ', '.join(via)
        parameters['timeout_seconds'] = str(timeout)
        with ctx.reporting.command_step(title + label, parameters) as add:
            yield add

    def _wait_options(self, argv, purpose):
        guard = getattr(self.resources, 'crash_guard', None)
        if (guard is not None and purpose == 'operation' and not self.resources.cleanup_active
                and argv[0] in ('ssh', 'sshpass')):
            return {'check_wait': guard.check}
        return {}

    def _log_command(self, log, argv):
        """The whole command line opens its log; the report step shows only what runs."""
        log.write(safe_output(('COMMAND ' + shlex.join(argv) + '\n').encode(), self.resources.secrets))
        # The process writes to the same descriptor, past Python's buffer.
        log.flush()

    def run(self, argv, label, timeout=60, input=None, check=True, *, cwd=None, shown=None, via=(), purpose='operation'):
        ctx = self.resources
        with self.record(argv, label, timeout, shown=shown, via=via, purpose=purpose) as add:
            with (ctx.output / f'{label}.log').open('ab') as log:
                self._log_command(log, argv)
                try:
                    proc = run_process(argv, input=input, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, env=ctx.env, cwd=cwd,
                        timeout=timeout if purpose == 'cleanup' else ctx.remaining(timeout),
                        **self._wait_options(argv, purpose))
                except McuCrashed as crash:
                    log.write(safe_output(crash.output or b'', ctx.secrets))
                    crash.output = None
                    raise
                except subprocess.TimeoutExpired as expired:
                    # Keep what the command printed before it hung. The message names
                    # the label only: an argv can carry a whole agent script.
                    log.write(safe_output(expired.stdout or b'', ctx.secrets))
                    raise CommandTimeout(f'{label}: no result within {expired.timeout:g} seconds') from None
                log.write(safe_output(proc.stdout, ctx.secrets))
            add('exit_code', proc.returncode)
            check_connection(argv, proc.returncode)
            if check and proc.returncode:
                tail = ('See sanitized controller evidence' if label in {'initial-state', 'prepare', 'mcu-identity'}
                        else safe_output(proc.stdout, ctx.secrets).decode(errors='replace')[-1200:])
                raise Failure(f'{label}: exit {proc.returncode}: {tail}')
        return proc

    def transfer(self, argv, label, *, stdin=None, stdout=None, timeout=100, shown=None, via=(), purpose='operation'):
        ctx = self.resources
        with self.record(argv, label, timeout, shown=shown, via=via, purpose=purpose) as add, \
                (ctx.output / f'{label}.log').open('wb') as log:
            self._log_command(log, argv)
            try:
                proc = run_process(argv, stdin=stdin, stdout=stdout or log, stderr=log,
                                   env=ctx.env, timeout=timeout if purpose == 'cleanup' else ctx.remaining(timeout),
                                   **self._wait_options(argv, purpose))
            except subprocess.TimeoutExpired as expired:
                raise CommandTimeout(f'{label}: no result within {expired.timeout:g} seconds') from None
            add('exit_code', proc.returncode)
            check_connection(argv, proc.returncode)
            if proc.returncode:
                raise Failure(label + ': transfer failed')

    @contextmanager
    def background(self, argv, label, timeout, *, shown=None, via=(), purpose='operation'):
        ctx = self.resources
        # A step spanning the process would adopt every step the test takes meanwhile.
        with self.record(argv, label, timeout, title='Start background command ', shown=shown, via=via, purpose=purpose):
            budget = timeout if purpose == 'cleanup' else ctx.remaining(timeout)
            if not math.isfinite(budget) or budget <= 0:
                raise ValueError('Background command requires a positive finite timeout')
            deadline = time.monotonic() + budget
        with (ctx.output / f'{label}.log').open('wb') as log:
            self._log_command(log, argv)
            process = spawn(argv, env=ctx.env, stdout=log, stderr=log)
            lock, timed_out = threading.Lock(), threading.Event()

            def expire():
                with lock:
                    if alive(process):
                        timed_out.set()
                        stop(process)

            timer = threading.Timer(max(0, deadline - time.monotonic()), expire)
            timer.daemon = True
            timer.start()
            pending = None
            try:
                yield process
            except BaseException as error:
                pending = error
                raise
            finally:
                timer.cancel()
                with lock:
                    status = process.poll()
                    stop(process)
                if timed_out.is_set():
                    message = f'{label}: background command exceeded its {budget:g} second budget'
                    if pending is None:
                        raise CommandTimeout(message)
                    pending.add_note(message)
                elif status is not None:
                    try:
                        check_connection(argv, status)
                    except ConnectionLost as error:
                        if pending is None:
                            raise
                        pending.add_note(str(error))


def check_ssh_target(address, username):
    """Accept only a literal IP address and a plain account name as an SSH destination."""
    try:
        ipaddress.ip_address(address)
    except ValueError:
        raise Failure('SSH address is not a literal IP address') from None
    if not isinstance(username, str) or not SSH_USERNAME.fullmatch(username):
        raise Failure('Invalid SSH username')


def json_reply(stdout, label):
    """The JSON object a helper prints as the last line of its output.

    The deployed SSH shell prints its device banner before the command output,
    so only the final line is the reply. Anything else is a failed command,
    never empty data.
    """
    try:
        reply = json.loads(stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        reply = None
    if not isinstance(reply, dict):
        raise Failure(f'{label}: the last line of output is not a JSON object')
    return reply


class Ssh:
    def __init__(self, resources: DeviceResources):
        self.resources = resources

    def _argv(self, command):
        ctx = self.resources
        if not ctx.network:
            raise Failure('no prepared SSH lease')
        network = ctx.network
        policy = 'yes' if getattr(ctx, 'ssh_strict_host_keys', False) else 'accept-new'
        argv = ['ssh', '-o', 'StrictHostKeyChecking=' + policy, '-o',
                f'UserKnownHostsFile={ctx.known_hosts}', '-o', 'ConnectTimeout=10',
                '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=3',
                '-p', str(network.get('port', 22)), network['username'] + '@' + network['address'], command]
        if network.get('password'):
            ctx.env['SSHPASS'] = network['password']
            if network['password'] not in ctx.secrets:
                ctx.secrets.append(network['password'])
            if ctx.reporting is not None:
                ctx.reporting.register_secret(network['password'])
            argv = ['sshpass', '-e', *argv]
        return argv

    def _via(self):
        """The SSH hop as the report names it; options and key files stay in the log."""
        network = self.resources.network
        port = int(network.get('port', 22))
        account = network['username'] + '@' if network.get('username') else ''
        return 'ssh ' + account + network['address'] + ('' if port == 22 else f' -p {port}')

    def _shown(self, argv, script=None, shown=None, via=()):
        program, wrappers = unwrap(argv, script)
        return {'shown': program if shown is None else shown, 'via': [self._via(), *wrappers, *via]}

    def run(self, argv, label, timeout=60, input=None, check=True, *, script=None, shown=None, via=(), purpose='operation'):
        """Run an argv on the DUT; ``script``, ``shown`` and ``via`` only change what the report shows."""
        return self.resources.commands.run(self._argv(shlex.join(argv)), label, timeout=timeout, input=input,
                                         check=check, purpose=purpose, **self._shown(argv, script, shown, via))

    def script(self, source, label, timeout=60, input=None, check=True, *, purpose='operation'):
        return self.resources.commands.run(self._argv(source), label, timeout=timeout, input=input,
                                         check=check, purpose=purpose, shown=source, via=[self._via()])

    def upload(self, path, contents, label, *, purpose='operation'):
        source = 'umask 077; mkdir -p ' + shlex.quote(str(Path(path).parent))
        source += '; cat > ' + shlex.quote(str(path))
        return self.script(source, label, input=contents, purpose=purpose)

    def extract(self, archive, destination, label, timeout=240, *, purpose='operation'):
        self.run(['mkdir', '-p', destination], 'create-workspace', purpose=purpose)
        argv = ['tar', '-xzf', '-', '-C', destination]
        with Path(archive).open('rb') as payload:
            self.resources.commands.transfer(self._argv(shlex.join(argv)), label, stdin=payload, timeout=timeout, purpose=purpose,
                                           **self._shown(argv))

    def download(self, argv, destination, label, timeout=100, *, purpose='operation'):
        require_available(self.resources, purpose=purpose)
        with Path(destination).open('wb') as stream:
            self.resources.commands.transfer(self._argv(shlex.join(argv)), label, stdout=stream, timeout=timeout, purpose=purpose,
                                           **self._shown(argv))

    def background(self, argv, label, timeout, *, shown=None, via=(), purpose='operation'):
        return self.resources.commands.background(self._argv(shlex.join(argv)), label, timeout, purpose=purpose,
                                                **self._shown(argv, shown=shown, via=via))
