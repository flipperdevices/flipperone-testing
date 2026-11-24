"""Scenario files of the DUT, as the host finds them and starts them.

This module is the only reader of SCENARIOS_ROOT: every host path to a scenario file and
the set of files delivered with it come from here, so a scenario that imports a sibling
cannot be started without it.
"""
import hashlib
import json
import re

from fone_testing.infrastructure.transports.commands import json_reply, safe_output
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import SCENARIOS_ROOT
from fone_testing.runtime.steps import step

# Declared siblings delivered with a scenario; every other scenario imports only the
# standard library.
SIBLINGS = {'user_update': ('profiles', 'profile_features')}

_NAME = re.compile(r'_?[a-z][a-z0-9_]*')
# A started scenario, its action and every extra word of its argv.
_WORD = re.compile(r'[a-z][a-z0-9_-]*')
# A transient unit the caller owns by this exact name; its request file is <unit>.json.
_UNIT = re.compile(r'[a-z0-9][a-z0-9-]*\.service')

# Exit 97 means the scenario files under $1 are absent, stale or symbolic links: $1 must be a
# directory and every line of the check list $2 (sha256sum's format, the bare name from
# column 67) must match a regular file. The host then delivers and runs the same call once
# more. Exit 96 means the request file $3 (when not empty) already exists or could not be
# written: noclobber alone would write through a symbolic link to a FIFO. The rest is the
# launch. Every value is a positional parameter; the text never changes. The checks read no
# stdin (the request is on it) and run before the launch changes PATH.
SCENARIO_GUARD = ('{ [ -d "$1" ] && ! [ -L "$1" ]; } || exit 97;'
                  ' (cd -- "$1" && printf "%s" "$2" | sha256sum --check --status --strict -'
                  ' && printf "%s" "$2" | cut -c67- | while IFS= read -r name; do'
                  ' if [ -L "$name" ]; then exit 1; fi; done) </dev/null || exit 97;'
                  ' if [ -n "$3" ]; then'
                  ' if [ -e "$3" ] || [ -L "$3" ]; then exit 96; fi;'
                  ' (umask 077; set -C; cat > "$3") || exit 96; fi;'
                  ' shift 3; exec "$@"')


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
    def run(self, name, action, request=None, *, label, timeout, args=(), sudo=True, check=False,
            budget=None, kill_after=None, private_mount=False, unit=None, runtime=None, secret=False):
        """Start scenario ``name`` on the DUT; ``(returncode, reply)``, reply the last stdout line as a JSON object.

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
        request that is ``secret`` or carries a secret is never written to a file.
        """
        ctx = self.context
        if isinstance(args, str):
            # A string would pass each of its characters as a word.
            raise ValueError(f'scenario args must be a sequence of words, not {args!r}')
        for word in (name, action, *args):
            if not isinstance(word, str) or not _WORD.fullmatch(word):
                raise ValueError(f'invalid scenario word {word!r}')
        payload = None if request is None else json.dumps(request).encode()
        if unit is not None:
            _check_unit(unit)
            if budget is not None or kill_after is not None:
                # An outer timeout would kill only the systemd-run client, not the work.
                raise ValueError('a unit outlives SSH; RuntimeMaxSec bounds it')
            if type(runtime) is not int or runtime < 1 or request is None:
                raise ValueError(f'a unit needs a request and a runtime in whole seconds, not {runtime!r}')
            # The transport already shows the SSH user and address in every step, so they may be
            # the request's values even when a secret (a password equal to the user) contains them.
            published = {(ctx.network or {}).get('username'), (ctx.network or {}).get('address')}
            # Decoded values, not the JSON text, which escapes quotes, backslashes and non-ASCII.
            if secret or any(found in value for value in _strings(json.loads(payload)) if value not in published
                             for found in ctx.secrets if found):
                raise ValueError(label + ': a secret request is never written to a request file on the DUT')
        elif runtime is not None:
            raise ValueError('runtime bounds a unit; give unit= with it')
        elif (budget is None) != (kill_after is None) or budget is not None and not all(
                type(value) is int and value > 0 for value in (budget, kill_after)):
            raise ValueError(f'budget and kill_after are positive whole seconds given together, '
                             f'not {budget!r} and {kill_after!r}')
        files = closure(name)
        directory = ctx.remote + '/scenarios'
        checks = ''.join(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n' for path in files)
        wrappers, via, request_file, shown = [], ['delivery check'], '', [name + '.py', action, *args]
        if unit is not None:
            request_file = f'{directory}/{unit}.json'
            shown.append(unit + '.json')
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
        # -B keeps bytecode out of the delivered directory.
        launch = [*wrappers, 'python3', '-B', f'{directory}/{name}.py', action, *args,
                  *([request_file] if request_file else [])]
        argv = [*(['sudo', '-n'] if sudo else []), 'sh', '-c', SCENARIO_GUARD, 'fone-scenario-check', directory,
                checks, request_file, *launch]

        def start():
            return ctx.shell.run(argv, label, timeout=timeout, input=payload, check=False,
                                 shown=shown, via=[*via, 'python3'])
        response = start()
        if response.returncode == 97:
            # Absent or stale in this root: deliver, then the same call once more.
            for path in files:
                ctx.shell.upload(f'{directory}/{path.name}', path.read_bytes(), label)
            response = start()
            if response.returncode == 97:
                raise Failure(label + ': the scenario files are still not verified on the DUT')
        if unit is not None and response.returncode == 96:
            raise Failure(label + ': the request file already exists on the DUT')
        if check and response.returncode:
            tail = safe_output(response.stdout, ctx.secrets).decode(errors='replace')[-1200:]
            raise Failure(f'{label}: exit {response.returncode}: {tail}')
        return response.returncode, json_reply(response.stdout, label)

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
