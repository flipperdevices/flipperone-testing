"""Bounded command execution and SSH framing, below semantic components."""
from contextlib import contextmanager, suppress
import hashlib
import ipaddress
import itertools
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import threading

from fone_testing.reporting.evidence.redaction import scrub_json, scrub_text
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure

SSH_USERNAME = re.compile(r'[a-z_][a-z0-9_-]*')

# Ssh.upload: $1 the directory, $2 the file name, $3 the sha256 of what stdin carries. The
# file appears complete or not at all, and never through a link: a symlinked or missing
# directory is refused, and the rename replaces a symbolic link at $1/$2 instead of writing
# through it (a directory there would take the file inside, so it is refused too).
UPLOAD = ('umask 077; mkdir -p -- "$1" || exit 1;'
          ' if [ -L "$1" ] || ! [ -d "$1" ]; then echo "upload: $1 is not a plain directory" >&2; exit 1; fi;'
          ' if [ -d "$1/$2" ]; then echo "upload: $1/$2 is a directory" >&2; exit 1; fi;'
          ' tmp=$(mktemp "$1/.upload.XXXXXX") || exit 1;'
          ' if cat > "$tmp" && printf "%s  %s\\n" "$3" "$tmp" | sha256sum --check --status --strict -'
          ' && mv -f -- "$tmp" "$1/$2"; then exit 0; fi;'
          ' rm -f -- "$tmp"; echo "upload: $1/$2 was not written intact" >&2; exit 1')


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
    def __init__(self, context):
        self.context = context

    @contextmanager
    def record(self, argv, label, timeout, *, title='Command ', shown=None, via=()):
        """Show the command as a step with parameters; its log keeps the output.

        ``shown`` is what runs by meaning (an argv or text) when ``argv`` wraps
        it, and ``via`` names the wrappers, outermost first. Yields
        ``add(name, value)`` for facts known when it ends. Steps, not attachment
        files: the run's evidence archive limits its file count.
        """
        ctx = self.context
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

    def _log_command(self, log, argv):
        """The whole command line opens its log; the report step shows only what runs."""
        log.write(safe_output(('COMMAND ' + shlex.join(argv) + '\n').encode(), self.context.secrets))
        # The process writes to the same descriptor, past Python's buffer.
        log.flush()

    def run(self, argv, label, timeout=60, input=None, check=True, *, cwd=None, shown=None, via=(), facts=None):
        """``facts(stdout)`` may return ``{name: value}`` to show on the step; it never changes the result."""
        ctx = self.context
        with self.record(argv, label, timeout, shown=shown, via=via) as add:
            with (ctx.output / f'{label}.log').open('ab') as log:
                self._log_command(log, argv)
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
            if facts is not None:
                try:
                    found = facts(proc.stdout)
                except (ValueError, TypeError, KeyError):
                    found = None
                if isinstance(found, dict):
                    for name, value in found.items():
                        add(name, value)
            check_connection(argv, proc.returncode)
            if check and proc.returncode:
                tail = ('See sanitized controller evidence' if label in {'initial-state', 'prepare', 'mcu-identity'}
                        else safe_output(proc.stdout, ctx.secrets).decode(errors='replace')[-1200:])
                raise Failure(f'{label}: exit {proc.returncode}: {tail}')
        return proc

    def transfer(self, argv, label, *, stdin=None, stdout=None, timeout=100, shown=None, via=()):
        ctx = self.context
        with self.record(argv, label, timeout, shown=shown, via=via) as add, \
                (ctx.output / f'{label}.log').open('wb') as log:
            self._log_command(log, argv)
            try:
                proc = subprocess.run(argv, stdin=stdin, stdout=stdout or log, stderr=log,
                                      env=ctx.env, timeout=ctx.remaining(timeout))
            except subprocess.TimeoutExpired as expired:
                raise CommandTimeout(f'{label}: no result within {expired.timeout:g} seconds') from None
            add('exit_code', proc.returncode)
            check_connection(argv, proc.returncode)
            if proc.returncode:
                raise Failure(label + ': transfer failed')

    @contextmanager
    def background(self, argv, label, timeout, *, input=None, shown=None, via=()):
        """``input`` is written to the process's stdin, which is then closed; it is not logged.

        The process is terminated once ``timeout`` (clamped by the run's deadline) elapses; a body
        that then completes normally raises CommandTimeout, a body's own exception is kept.
        The log is scrubbed only after the process ended: the process writes to the file itself,
        and while it runs only the host's own readiness checks read it. It is scrubbed without
        reformatting, because the reply's last line is read from it after the context.
        """
        ctx = self.context
        # A step spanning the process would adopt every step the test takes meanwhile.
        with self.record(argv, label, timeout, title='Start background command ', shown=shown, via=via):
            pass
        path = ctx.output / f'{label}.log'
        expired = threading.Event()
        try:
            with path.open('wb') as log:
                self._log_command(log, argv)
                seconds = ctx.remaining(timeout)
                if input is None:
                    process = subprocess.Popen(argv, env=ctx.env, stdout=log, stderr=log)
                else:
                    process = subprocess.Popen(argv, env=ctx.env, stdin=subprocess.PIPE, stdout=log, stderr=log)
                timer = threading.Timer(seconds, _expire, (process, expired))
                timer.daemon = True
                timer.start()
                try:
                    if input is not None:
                        # A process that already died has closed the pipe; the caller reads its status.
                        with suppress(BrokenPipeError):
                            process.stdin.write(input)
                        with suppress(BrokenPipeError):
                            process.stdin.close()
                    yield process
                finally:
                    timer.cancel()
                    # A timer already firing finishes first, so ``expired`` is final below.
                    timer.join()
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
        finally:
            self._scrub_log(path)
        if expired.is_set():
            raise CommandTimeout(f'{label}: no result within {seconds:g} seconds')

    def _scrub_log(self, path):
        """Mask secrets in a log after its process ended; the COMMAND line was masked when written."""
        command, newline, rest = path.read_bytes().partition(b'\n')
        path.write_bytes(command + newline + scrub_text(rest.decode(errors='replace'), self.context.secrets).encode())


def _expire(process, expired):
    """Terminate a background process still running at its timeout, by its own pid; kill it after a grace."""
    if process.poll() is not None:
        return
    expired.set()
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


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

    def _via(self):
        """The SSH hop as the report names it; options and key files stay in the log."""
        network = self.context.network
        port = int(network.get('port', 22))
        account = network['username'] + '@' if network.get('username') else ''
        return 'ssh ' + account + network['address'] + ('' if port == 22 else f' -p {port}')

    def _shown(self, argv, script=None, shown=None, via=()):
        program, wrappers = unwrap(argv, script)
        return {'shown': program if shown is None else shown, 'via': [self._via(), *wrappers, *via]}

    def run(self, argv, label, timeout=60, input=None, check=True, *, script=None, shown=None, via=(), facts=None):
        """Run an argv on the DUT; ``script``, ``shown``, ``via`` and ``facts`` only change what the report shows."""
        return self.context.commands.run(self._argv(shlex.join(argv)), label, timeout=timeout, input=input,
                                         check=check, facts=facts, **self._shown(argv, script, shown, via))

    def script(self, source, label, timeout=60, input=None, check=True):
        return self.context.commands.run(self._argv(source), label, timeout=timeout, input=input,
                                         check=check, shown=source, via=[self._via()])

    def upload(self, path, contents, label):
        """Write ``contents`` to the DUT file ``path`` whole or not at all: a checked temporary file renamed over it."""
        path = PurePosixPath(path)
        argv = ['sh', '-c', UPLOAD, 'fone-upload', str(path.parent), path.name, hashlib.sha256(contents).hexdigest()]
        return self.run(argv, label, input=contents, shown=['upload', str(path)], via=['verified rename'])

    def extract(self, archive, destination, label, timeout=240):
        self.run(['mkdir', '-p', destination], 'create-workspace')
        argv = ['tar', '-xzf', '-', '-C', destination]
        with Path(archive).open('rb') as payload:
            self.context.commands.transfer(self._argv(shlex.join(argv)), label, stdin=payload, timeout=timeout,
                                           **self._shown(argv))

    def download(self, argv, destination, label, timeout=100):
        with Path(destination).open('wb') as stream:
            self.context.commands.transfer(self._argv(shlex.join(argv)), label, stdout=stream, timeout=timeout,
                                           **self._shown(argv))

    def background(self, argv, label, timeout, *, input=None, shown=None, via=()):
        return self.context.commands.background(self._argv(shlex.join(argv)), label, timeout, input=input,
                                                **self._shown(argv, shown=shown, via=via))
