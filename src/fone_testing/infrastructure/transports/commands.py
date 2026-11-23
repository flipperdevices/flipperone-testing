"""Bounded command execution and SSH framing, below semantic components."""
from contextlib import contextmanager
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import shlex
import subprocess

from fone_testing.reporting.evidence.redaction import scrub_json, scrub_text
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure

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


class Commands:
    def __init__(self, context):
        self.context = context

    @contextmanager
    def record(self, argv, label, timeout, *, title='Command '):
        """Show the command as a step with parameters; its log keeps the output.

        Yields ``add(name, value)`` for facts known when it ends. Steps, not
        attachment files: the run's evidence archive limits its file count.
        """
        ctx = self.context
        if ctx.reporting is None:
            yield lambda name, value: None
            return
        for secret in ctx.secrets:
            ctx.reporting.register_secret(secret)
        parameters = {'command': shlex.join(str(brief(part)) for part in argv), 'timeout_seconds': f'{timeout:g}'}
        with ctx.reporting.command_step(title + label, parameters) as add:
            yield add

    def run(self, argv, label, timeout=60, input=None, check=True, *, cwd=None):
        ctx = self.context
        with self.record(argv, label, timeout) as add:
            with (ctx.output / f'{label}.log').open('ab') as log:
                log.write(safe_output(('COMMAND ' + shlex.join(argv) + '\n').encode(), ctx.secrets))
                try:
                    proc = subprocess.run(argv, input=input, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, env=ctx.env, cwd=cwd, timeout=ctx.remaining(timeout))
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

    def transfer(self, argv, label, *, stdin=None, stdout=None, timeout=100):
        ctx = self.context
        with self.record(argv, label, timeout), (ctx.output / f'{label}.log').open('wb') as log:
            proc = subprocess.run(argv, stdin=stdin, stdout=stdout or log, stderr=log,
                                  env=ctx.env, timeout=ctx.remaining(timeout))
            check_connection(argv, proc.returncode)
            if proc.returncode:
                raise Failure(label + ': transfer failed')

    @contextmanager
    def background(self, argv, label, timeout):
        ctx = self.context
        # A step spanning the process would adopt every step the test takes meanwhile.
        with self.record(argv, label, timeout, title='Start background command '):
            pass
        with (ctx.output / f'{label}.log').open('wb') as log:
            process = subprocess.Popen(argv, env=ctx.env, stdout=log, stderr=log)
            try:
                yield process
            finally:
                status = process.poll()
                if status is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                else:
                    check_connection(argv, status)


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
    def __init__(self, context):
        self.context = context

    def _argv(self, command):
        ctx = self.context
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

    def run(self, argv, label, timeout=60, input=None, check=True):
        return self.context.commands.run(self._argv(shlex.join(argv)), label,
                                         timeout=timeout, input=input, check=check)

    def script(self, source, label, timeout=60, input=None, check=True):
        return self.context.commands.run(self._argv(source), label,
                                         timeout=timeout, input=input, check=check)

    def upload(self, path, contents, label):
        source = 'umask 077; mkdir -p ' + shlex.quote(str(Path(path).parent))
        source += '; cat > ' + shlex.quote(str(path))
        return self.script(source, label, input=contents)

    def extract(self, archive, destination, label, timeout=240):
        self.run(['mkdir', '-p', destination], 'create-workspace')
        with Path(archive).open('rb') as payload:
            self.context.commands.transfer(self._argv(shlex.join(['tar', '-xzf', '-', '-C', destination])),
                                            label, stdin=payload, timeout=timeout)

    def download(self, argv, destination, label, timeout=100):
        with Path(destination).open('wb') as stream:
            self.context.commands.transfer(self._argv(shlex.join(argv)), label, stdout=stream, timeout=timeout)

    def background(self, argv, label, timeout):
        return self.context.commands.background(self._argv(shlex.join(argv)), label, timeout)
