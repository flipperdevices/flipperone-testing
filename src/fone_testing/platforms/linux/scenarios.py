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

# Declared siblings delivered with a scenario; every other scenario imports only the
# standard library.
SIBLINGS = {'user_update': ('profiles', 'profile_features')}

_NAME = re.compile(r'_?[a-z][a-z0-9_]*')
# A started scenario, its action and every extra word of its argv.
_WORD = re.compile(r'[a-z][a-z0-9_-]*')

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


class Scenarios(Component):
    def run(self, name, action, request=None, *, label, timeout, args=(), sudo=True, check=False,
            budget=None, kill_after=None, private_mount=False):
        """Start scenario ``name`` on the DUT; ``(returncode, reply)``, reply the last stdout line as a JSON object.

        The files are checked by hash in the same SSH call that starts them and delivered
        only when the check fails; the host remembers nothing of what it delivered, since
        each root of the DUT has its own /var/tmp. The request travels on stdin only.
        ``private_mount`` runs the scenario in its own mount namespace, so a mount it leaves
        behind dies with it; ``budget`` with ``kill_after`` bounds it on the DUT itself,
        whatever happens to the SSH session.
        """
        ctx = self.context
        if isinstance(args, str):
            # A string would pass each of its characters as a word.
            raise ValueError(f'scenario args must be a sequence of words, not {args!r}')
        for word in (name, action, *args):
            if not isinstance(word, str) or not _WORD.fullmatch(word):
                raise ValueError(f'invalid scenario word {word!r}')
        if (budget is None) != (kill_after is None) or budget is not None and not all(
                type(value) is int and value > 0 for value in (budget, kill_after)):
            raise ValueError(f'budget and kill_after are positive whole seconds given together, '
                             f'not {budget!r} and {kill_after!r}')
        files = closure(name)
        directory = ctx.remote + '/scenarios'
        checks = ''.join(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n' for path in files)
        wrappers, via = [], ['delivery check']
        if private_mount:
            wrappers += ['unshare', '--mount', '--propagation', 'private']
            via.append('unshare --mount')
        if budget is not None:
            wrappers += ['timeout', f'--kill-after={kill_after}', str(budget)]
            via.append(f'timeout {budget}s')
        # -B keeps bytecode out of the delivered directory.
        launch = [*wrappers, 'python3', '-B', f'{directory}/{name}.py', action, *args]
        argv = [*(['sudo', '-n'] if sudo else []), 'sh', '-c', SCENARIO_GUARD, 'fone-scenario-check', directory,
                checks, '', *launch]
        payload = None if request is None else json.dumps(request).encode()

        def start():
            return ctx.shell.run(argv, label, timeout=timeout, input=payload, check=False,
                                 shown=[name + '.py', action, *args], via=[*via, 'python3'])
        response = start()
        if response.returncode == 97:
            # Absent or stale in this root: deliver, then the same call once more.
            for path in files:
                ctx.shell.upload(f'{directory}/{path.name}', path.read_bytes(), label)
            response = start()
            if response.returncode == 97:
                raise Failure(label + ': the scenario files are still not verified on the DUT')
        if check and response.returncode:
            tail = safe_output(response.stdout, ctx.secrets).decode(errors='replace')[-1200:]
            raise Failure(f'{label}: exit {response.returncode}: {tail}')
        return response.returncode, json_reply(response.stdout, label)
