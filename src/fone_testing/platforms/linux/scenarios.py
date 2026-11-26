"""Scenario files of the DUT, as the host finds them and starts them.

This module is the only reader of SCENARIOS_ROOT: every host path to a scenario file and
the set of files delivered with it come from here, so a scenario that imports a sibling
cannot be started without it.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import PurePosixPath
import re
import subprocess
import time

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.platforms.linux.tools import bundle_guard
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, NotLaunched
from fone_testing.runtime.paths import SCENARIOS_ROOT
from fone_testing.runtime.steps import step

# Declared siblings delivered with a scenario; every other scenario imports only the
# standard library.
SIBLINGS = {'user_update': ('profiles', '_profile_volume'), 'launcher': ('_watchdog',), 'health': ('_watchdog',),
            'storage': ('_watchdog',), 'kselftest': ('_watchdog',), 'flipctl_ipc': ('_panel',),
            'flipctl_frame': ('_panel',), 'apps_remove': ('_panel',), 'apps_unknown': ('_panel',),
            'apps_lifecycle': ('_panel',), 'mediabox_service': ('_panel',),
            'profile_tools_lifecycle': ('_profile_volume',), 'linux_update': ('_profile_volume',)}
# The DUT's interpreter for a scenario on the tool bundle's PATH (Debian's python3, bench record: 3.13).
SYSTEM_PYTHON = '/usr/bin/python3'

_NAME = re.compile(r'_?[a-z][a-z0-9_]*')
# A started scenario, its action and every extra word of its argv.
_WORD = re.compile(r'[a-z][a-z0-9_-]*')
# A transient unit the caller owns by this exact name; its request file is <unit>.json.
_UNIT = re.compile(r'[a-z0-9][a-z0-9-]*\.service')
# A shorter secret refuses a request file only when a string of the request equals it: inside
# longer text it matches profile, connection and unit names by chance.
SUBSTRING_SECRET = 8

# Exit 97 means the scenario files under $1 are absent, stale or symbolic links: $1 must be a
# directory and every line of the check list $2 (sha256sum's format, the bare name from
# column 67) must match a regular file. The host then delivers and runs the same call once
# more. Exit 96 means the request file $3 (when not empty) already exists or could not be
# written: noclobber alone would write through a symbolic link to a FIFO. The rest is the
# launch. Every value is a positional parameter; the text never changes. The checks read no
# stdin (the request is on it) and run before the launch changes PATH. A refusal writes
# nothing to stdout, which carries the reply or is the result file: uutils sha256sum
# (Ubuntu 26.04) names a missing file there even under --status; stderr keeps its reason.
SCENARIO_GUARD = ('{ [ -d "$1" ] && ! [ -L "$1" ]; } || exit 97;'
                  ' (cd -- "$1" && printf "%s" "$2" | sha256sum --check --status --strict - >/dev/null'
                  ' && printf "%s" "$2" | cut -c67- | while IFS= read -r name; do'
                  ' if [ -L "$name" ]; then exit 1; fi; done) </dev/null || exit 97;'
                  ' if [ -n "$3" ]; then'
                  ' if [ -e "$3" ] || [ -L "$3" ]; then exit 96; fi;'
                  ' (umask 077; set -C; cat > "$3") || exit 96; fi;'
                  ' shift 3; exec "$@"')

# A background start: the rest (the guarded launch) runs with its stdout in the result file
# $1, which the host reads while the scenario runs. Exit 97 when the directory of $1 is
# absent or a link (the first use in a root; the delivery creates it, the guard would
# refuse it anyway). Exit 96 when $1 already exists or is a symbolic link: noclobber alone
# would write through a link to a FIFO. Not exec'd: when the guard refuses with 97, the
# still-empty file is removed, so no empty attempt is left behind.
OUTPUT_WRAPPER = ('{ [ -d "${1%/*}" ] && ! [ -L "${1%/*}" ]; } || exit 97;'
                  ' if [ -e "$1" ] || [ -L "$1" ]; then exit 96; fi;'
                  ' out=$1; shift; set -C; "$@" > "$out"; status=$?;'
                  ' if [ "$status" -eq 97 ] && ! [ -s "$out" ]; then rm -f -- "$out"; fi;'
                  ' exit "$status"')
# The final read of a result file removes it in the same call.
RESULT_READ = 'cat -- "$1"; status=$?; rm -f -- "$1"; exit "$status"'
# Seconds between two reads of a result file while waiting for the ready reply.
READY_POLL = 0.2

# The keys of a scenario's reply envelope; ``error_code`` is the one optional key, only on a failure.
ENVELOPE_KEYS = ('status', 'value', 'error', 'diagnostics', 'steps')
_ERROR_CODE = re.compile(r'[a-z][a-z0-9_]*')


def scenario_reply(stdout, returncode, label, *, budget=None):
    """The envelope a scenario printed as its last line, checked against its exit code.

    The one parser of scenario replies, so every caller gets the same exact exception types.
    A reply that breaks the schema or contradicts the exit code is a protocol error: a
    Failure, also for a caller that collects failed envelopes. Exit 2 goes with
    ``error_code: refused`` and only with it; exit 124 (GNU timeout) goes with a failed
    envelope only when the call had an outer ``budget``.
    """
    reply = json_reply(stdout, label)
    status, error = reply.get('status'), reply.get('error')
    if (not set(ENVELOPE_KEYS) <= set(reply) <= {*ENVELOPE_KEYS, 'error_code'}
            or status not in ('passed', 'failed')
            or (error is not None if status == 'passed' else not isinstance(error, str) or not error)
            or 'error_code' in reply and (status != 'failed' or not isinstance(reply['error_code'], str)
                                          or not _ERROR_CODE.fullmatch(reply['error_code']))
            or not isinstance(reply['diagnostics'], dict) or not isinstance(reply['steps'], list)):
        raise Failure(label + ': the reply is not a scenario envelope')
    allowed = {0} if status == 'passed' else {1, 2, *([124] if budget is not None else [])}
    if returncode not in allowed:
        raise Failure(f'{label}: exit {returncode} contradicts the reply status {status}')
    # A refusal started nothing and exits 2; a failure that exited 2 would skip the caller's errors=.
    code = reply.get('error_code')
    if status == 'failed' and (returncode == 2) != (code == 'refused'):
        raise Failure(f'{label}: exit {returncode} contradicts the reply error_code {code or "(none)"}')
    return reply


def scenario_failure(reply, returncode, label, *, errors=None, failure=None, budget=None):
    """The exception a failed envelope raises; the caller raises it.

    The caller owns its typed exceptions: ``errors`` maps an ``error_code`` to one, and
    only at exit 1 (exit 2 is a refusal, 124 the outer timeout). Every other failure is
    exactly Failure, never a subclass, with the caller's ``failure`` template. The
    instance carries the envelope as ``.reply``.
    """
    code = reply.get('error_code')
    if returncode == 1 and code in (errors or {}):
        error = errors[code](reply['error'])
    else:
        text = reply['error'] if returncode != 124 else f'timed out after {budget} s on the DUT: ' + reply['error']
        error = Failure((failure or '{label}: {error}').format(label=label, error=text))
    error.reply = reply
    return error


def scenario_file(name):
    """The host path of scenario ``name``; a ValueError for a malformed or unknown name."""
    if not _NAME.fullmatch(name):
        raise ValueError(f'invalid scenario name {name!r}')
    path = SCENARIOS_ROOT / (name + '.py')
    if not path.is_file():
        raise ValueError(f'no scenario file {path.name}')
    return path


def closure(name):
    """The files delivered to run scenario ``name``: its own file first, then its declared siblings."""
    return (scenario_file(name), *(scenario_file(sibling) for sibling in SIBLINGS.get(name, ())))


def _guarded(files, directory, request_file, launch, sudo):
    """The argv that checks ``files`` in ``directory`` and then executes ``launch``."""
    checks = ''.join(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n' for path in files)
    return [*(['sudo', '-n'] if sudo else []), 'sh', '-c', SCENARIO_GUARD, 'fone-scenario-check', directory,
            checks, request_file, *launch]


class Started:
    """A background scenario that is ready: ``ready`` is the line it accepted, ``result`` its final envelope."""

    def __init__(self, scenarios, label, path, process, ready):
        self.scenarios, self.label, self.path, self.process, self.ready = scenarios, label, path, process, ready

    def result(self, wait, *, check=True, attach=None, failure=None, errors=None):
        """The scenario's envelope once it ended within ``wait`` seconds; the read removes its result file.

        The envelope is the result file's last line, judged against the scenario's exit code
        by ``Scenarios.reply`` with these options. The local ssh's status is that exit code
        only while the background SSH is intact: 255 (a lost connection) and a negative status
        (the transport's own timer) are the transport's, so a complete envelope is then judged
        by the exit code its own status implies. A missing or garbled reply stays a protocol error.
        """
        try:
            returncode = self.process.wait(wait)
        except subprocess.TimeoutExpired:
            raise Failure(f'{self.label}: the scenario did not end within {wait:g} s') from None
        label = self.label + '-result'
        response = self.scenarios.context.shell.run(['sh', '-c', RESULT_READ, 'fone-scenario-result', self.path],
                                                    label, shown=['cat', self.path], via=['removed after the read'])
        if returncode == 255 or returncode < 0:
            reply = json_reply(response.stdout, label)
            if reply.get('status') == 'passed':
                returncode = 0
            elif reply.get('status') == 'failed':
                returncode = 2 if reply.get('error_code') == 'refused' else 1
        return self.scenarios.reply(response.stdout, returncode, label, check=check, attach=attach,
                                    failure=failure, errors=errors)


def _check_unit(unit):
    if not isinstance(unit, str) or not _UNIT.fullmatch(unit):
        raise ValueError(f'invalid unit name {unit!r}')


def _strings(value):
    """Every string of a decoded JSON value: keys, values and list items at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


class Scenarios(Component):
    def refuse_request_file(self, request, label, *, secret=False):
        """A ValueError when ``request`` may not be written to a unit's request file; no DUT call.

        Refused when ``secret``, when a string of the request (key or value, decoded) equals a
        registered secret, or when it contains one of at least SUBSTRING_SECRET characters.
        The transport already shows the SSH user and address in every step, so they may be
        the request's values even when a secret (a password equal to the user) matches them.
        A caller that records ownership of a unit asks this first, so a refusal records nothing.
        """
        network = self.context.network or {}
        published = {network.get('username'), network.get('address')}
        # Decoded values, not the JSON text, which escapes quotes, backslashes and non-ASCII.
        if secret or any(value == found or len(found) >= SUBSTRING_SECRET and found in value
                         for value in _strings(json.loads(json.dumps(request))) if value not in published
                         for found in self.context.secrets if found):
            raise ValueError(label + ': a secret request is never written to a request file on the DUT')

    def run(self, name, action, request=None, *, label, timeout, args=(), sudo=True, check=True,
            budget=None, kill_after=None, private_mount=False, unit=None, runtime=None, secret=False,
            tools_path=False, shown=None, facts=None, attach=None, failure=None, errors=None):
        """Start scenario ``name`` on the DUT; its reply envelope, as ``reply`` judges it.

        One reply shape for every scenario: ``check``, ``attach``, ``failure`` and ``errors``
        are ``reply``'s options, and a failed envelope raises by default. ``check=False`` is
        only for a caller that records every reply before its verdict.

        The files are checked by hash in the same SSH call that starts them and delivered
        only when the check fails; the host remembers nothing of what it delivered, since
        each root of the DUT has its own /var/tmp. The request travels on stdin only.
        ``private_mount`` runs the scenario in its own mount namespace, so a mount it leaves
        behind dies with it; ``budget`` with ``kill_after`` bounds it on the DUT itself,
        whatever happens to the SSH session.

        ``unit`` is the lease opt-out: work that must outlive SSH runs in that transient
        systemd unit, bounded by ``runtime`` (RuntimeMaxSec) and stopped by the cancel fence
        /run/<unit>.cancelled plus the caller's drain. The guard writes the request into
        <unit>.json (root's, 0600) in the same call, and the scenario reads it from there; a
        request ``refuse_request_file`` refuses is never written to a file.

        ``tools_path`` runs the scenario on the tool bundle: the bundle check (exit 95, then
        ``dut.tools.ensure()`` and the same call once more) runs after the delivery check's
        exec and before the bundle's bin/ comes first on PATH, and the system interpreter is
        started by path, since env would otherwise find a python3 in that bin/. It refuses a
        unit, whose request file would be written before the bundle check, and an outer
        timeout, which would make python3 no longer sudo's direct child. ``shown`` replaces
        the command the report shows (the scenario's words then end ``via``); ``facts`` goes
        to the transport's report step.
        """
        ctx = self.context
        # Without a request the scenario still gets an empty stdin, never the controller's.
        payload = b'' if request is None else json.dumps(request).encode()
        if tools_path and unit is not None:
            raise ValueError('tools_path refuses a unit: its request file would be written before the bundle check')
        if tools_path and (budget is not None or kill_after is not None):
            raise ValueError("tools_path refuses an outer timeout: python3 would no longer be sudo's direct child")
        if unit is not None:
            _check_unit(unit)
            if budget is not None or kill_after is not None:
                # An outer timeout would kill only the systemd-run client, not the work.
                raise ValueError('a unit outlives SSH; RuntimeMaxSec bounds it')
            if type(runtime) is not int or runtime < 1 or request is None:
                raise ValueError(f'a unit needs a request and a runtime in whole seconds, not {runtime!r}')
        elif runtime is not None:
            raise ValueError('runtime bounds a unit; give unit= with it')
        elif (budget is None) != (kill_after is None) or budget is not None and not all(
                type(value) is int and value > 0 for value in (budget, kill_after)):
            raise ValueError(f'budget and kill_after are positive whole seconds given together, '
                             f'not {budget!r} and {kill_after!r}')
        argv, shown, via = self._launch(name, action, args, sudo=sudo, private_mount=private_mount,
                                        tools_path=tools_path, shown=shown, unit=unit, runtime=runtime,
                                        budget=budget, kill_after=kill_after)
        if unit is not None:
            # A caller that records the unit asks before it does; this is the backstop.
            self.refuse_request_file(request, label, secret=secret)
        tried = set()
        while True:
            response = ctx.shell.run(argv, label, timeout=timeout, input=payload, check=False, shown=shown, via=via,
                                     **({} if facts is None else {'facts': facts}))
            if not self.recover(name, response.returncode, label, tried, tools_path=tools_path):
                break
        if unit is not None and response.returncode == 96:
            # One code for both: an existing path, or a write that failed (no space, I/O error).
            raise NotLaunched(label + ': the request file already exists or could not be written on the DUT')
        return self.reply(response.stdout, response.returncode, label, budget=budget, check=check, attach=attach,
                          failure=failure, errors=errors)

    def reply(self, stdout, returncode, label, *, budget=None, check=True, attach=None, failure=None, errors=None):
        """The envelope of a finished scenario: its steps replayed, attached once, raised when failed.

        ``scenario_reply`` checks it first, so a protocol error raises even with
        ``check=False``. The attachment under the title ``attach`` leaves out
        ``value.output``, a tool's raw output kept for host parsers; the returned envelope
        keeps it. A failed envelope raises ``scenario_failure``'s exception unless ``check``
        is false, for a caller that records it before its verdict.
        """
        reply = scenario_reply(stdout, returncode, label, budget=budget)
        self.replay(reply['steps'])
        if attach is not None:
            value = reply['value']
            if isinstance(value, dict) and 'output' in value:
                value = {key: item for key, item in value.items() if key != 'output'}
            self.attach(attach, {**reply, 'value': value})
        if check and reply['status'] == 'failed':
            raise scenario_failure(reply, returncode, label, errors=errors, failure=failure, budget=budget)
        return reply

    def command(self, name, action, *, args=(), sudo=True, private_mount=False, tools_path=False, shown=None):
        """``(argv, shown, via)`` of the guarded start ``run`` builds, for a caller that starts it itself.

        No unit and no outer timeout; the caller hands a guard's exit code to ``recover``.
        """
        return self._launch(name, action, args, sudo=sudo, private_mount=private_mount, tools_path=tools_path,
                            shown=shown)

    def recover(self, name, code, label, tried, *, tools_path=False):
        """True when ``code`` was a guard's refusal and is recovered, so the caller starts ``name`` again.

        97: the scenario files are delivered under ``label``; 95, with ``tools_path``: the
        tool bundle (``dut.tools.ensure()``). Each code once per ``tried``, the caller's set
        for one call: a second refusal raises NotLaunched. Any other code is the scenario's: False.
        """
        if code == 97:
            missing = 'the scenario files are'
        elif code == 95 and tools_path:
            missing = 'the workload bundle is'
        else:
            return False
        if code in tried:
            raise NotLaunched(f'{label}: {missing} still not verified on the DUT')
        tried.add(code)
        if code == 97:
            # Absent or stale in this root: deliver, then the same call once more.
            self._deliver(closure(name), self.context.remote + '/scenarios', label)
        else:
            self.context.dut.tools.ensure()
        return True

    def _launch(self, name, action, args, *, sudo, private_mount, tools_path, shown, unit=None, runtime=None,
                budget=None, kill_after=None):
        """``(argv, shown, via)`` of the guarded start of scenario ``name``; names and wrappers checked first."""
        ctx = self.context
        if isinstance(args, str):
            # A string would pass each of its characters as a word.
            raise ValueError(f'scenario args must be a sequence of words, not {args!r}')
        for word in (name, action, *args):
            if not isinstance(word, str) or not _WORD.fullmatch(word):
                raise ValueError(f'invalid scenario word {word!r}')
        if not sudo and (unit is not None or private_mount):
            # A system unit and a mount namespace need root; the request file is root's.
            raise ValueError('unit and private_mount run under sudo; sudo=False refuses them')
        files = closure(name)
        directory = ctx.remote + '/scenarios'
        wrappers, via, request_file, words = [], ['delivery check'], '', [name + '.py', action, *args]
        if unit is not None:
            request_file = f'{directory}/{unit}.json'
            words.append(unit + '.json')
            wrappers += ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=' + unit,
                         '--property=Type=exec', '--property=Slice=system.slice',
                         '--property=KillMode=control-group', '--property=SendSIGKILL=yes',
                         '--property=TimeoutStopSec=10s', f'--property=RuntimeMaxSec={runtime}',
                         f'--property=ExecCondition=/usr/bin/test ! -e /run/{unit}.cancelled']
            via.append('systemd-run')
        if private_mount:
            wrappers += ['unshare', '--mount', '--propagation', 'private']
            via.append('unshare --mount')
        if budget is not None:
            wrappers += ['timeout', f'--kill-after={kill_after}', str(budget)]
            via.append(f'timeout {budget}s')
        if tools_path:
            # Every link of the chain is an exec, so python3 stays sudo's direct child.
            wrappers += [*bundle_guard(ctx, launch=True), 'env',
                         f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin']
            via += ['bundle check', 'env PATH']
        # -B keeps bytecode out of the delivered directory.
        launch = [*wrappers, SYSTEM_PYTHON if tools_path else 'python3', '-B', f'{directory}/{name}.py', action,
                  *args, *([request_file] if request_file else [])]
        via.append('python3')
        if shown is None:
            shown = words
        else:
            via.append(' '.join(words))
        return _guarded(files, directory, request_file, launch, sudo), shown, via

    @contextmanager
    def start(self, name, action, request=None, *, label, timeout, ready, ready_seconds, sudo=True):
        """Start scenario ``name`` in the background; yields a Started once ``ready`` accepts its last line.

        The scenario's stdout goes to the result file <label>.<attempt>.out in the scenario
        directory, read while it runs: the background log carries the SSH banner and stderr,
        so no reply is ever read from it. Delivery and the request on stdin are as in ``run``;
        ``timeout`` bounds the local ssh for the whole context. Leaving the context ends the
        local ssh; the scenario's own bound ends the device side.
        """
        ctx = self.context
        for word in (name, action, label):
            # The label also names the result file on the DUT.
            if not isinstance(word, str) or not _WORD.fullmatch(word):
                raise ValueError(f'invalid scenario word {word!r}')
        payload = b'' if request is None else json.dumps(request).encode()
        files = closure(name)
        directory = ctx.remote + '/scenarios'
        guarded = _guarded(files, directory, '', ['python3', '-B', f'{directory}/{name}.py', action], sudo)
        for attempt in (1, 2):
            path = f'{directory}/{label}.{attempt}.out'
            argv = ['sh', '-c', OUTPUT_WRAPPER, 'fone-scenario-output', path, *guarded]
            via = ['output > ' + PurePosixPath(path).name, *(['sudo'] if sudo else []), 'delivery check', 'python3']
            with ctx.shell.background(argv, label, timeout, input=payload, shown=[name + '.py', action],
                                      via=via) as process:
                reply, status = self._wait_ready(process, path, label, ready, ready_seconds)
                if status is None:
                    yield Started(self, label, path, process, reply)
                    return
            if status == 96:
                raise NotLaunched(f'{label}: the result file {path} already exists on the DUT')
            if status != 97:
                error = (reply or {}).get('error')
                raise Failure(f'{label}: the scenario ended before it was ready (exit {status})'
                              + (f': {error}' if error else ''))
            if attempt == 2:
                raise NotLaunched(label + ': the scenario files are still not verified on the DUT')
            # Absent or stale in this root: deliver, then start once more under a new result file.
            # A run label: the second background start rewrites <label>.log, the upload lines stay.
            self._deliver(files, directory, label + '-listener')

    def _wait_ready(self, process, path, label, ready, seconds):
        """``(reply, None)`` once ``ready(reply)`` holds for the last line of ``path``; ``(reply, status)`` if it ended.

        The status is taken before the read: a scenario that printed its ready line and
        then ended counts as ready, and its result follows in the same file.
        """
        deadline = time.monotonic() + seconds
        while True:
            status = process.poll()
            output = self.context.shell.run(['cat', path], label + '-listener', check=False).stdout
            try:
                reply = json_reply(output, label + '-listener')
            except Failure:
                # Nothing printed yet, or a line still being written.
                reply = None
            if reply is not None and ready(reply):
                return reply, None
            if status is not None:
                return reply, status
            if time.monotonic() >= deadline:
                raise Failure(f'{label}: the scenario was not ready within {seconds:g} s')
            time.sleep(READY_POLL)

    def _deliver(self, files, directory, label):
        """Upload ``files`` after the guard refused with 97, so a failed upload started nothing.

        A lost or timed-out transport stays what it is: the caller cannot use SSH to clean up.
        """
        try:
            for path in files:
                self.context.shell.upload(f'{directory}/{path.name}', path.read_bytes(), label)
        except (ConnectionLost, CommandTimeout):
            raise
        except Failure as error:
            raise NotLaunched(str(error)) from error

    @step('Remove the delivered scenario files from the DUT')
    def remove(self, name, *, label, requests=()):
        """Delete scenario ``name``'s delivered files and the request files of the ``requests`` units.

        Under sudo: the guard wrote each request file as root.
        """
        if isinstance(requests, str):
            raise ValueError(f'requests must be a sequence of unit names, not {requests!r}')
        for unit in requests:
            _check_unit(unit)
        directory = self.context.remote + '/scenarios'
        self.context.shell.run(['sudo', '-n', 'rm', '-f', '--', *(f'{directory}/{path.name}' for path in closure(name)),
                                *(f'{directory}/{unit}.json' for unit in requests)], label, timeout=15)
