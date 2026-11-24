"""A fake DUT shell that answers the scenario guard from the files the host uploaded to it.

Everything here is adapter code: how today's runner builds its guarded launch. It may
change in Phases 5-7.
"""
import hashlib
from types import SimpleNamespace

from fone_testing.platforms.linux.scenarios import SCENARIO_GUARD
from fone_testing.runtime.errors import Failure


# adapter: may change in Phases 5-7
def split_guarded(argv):
    """The parts of a guarded scenario launch; None for any other argv.

    ``sudo`` (the argv starts ``sudo -n``), ``directory`` ($1), ``checks`` ({name: digest}
    from the check list $2), ``request_path`` ($3, None when empty) and ``launch`` (the
    argv the guard executes).
    """
    argv = list(argv)
    if SCENARIO_GUARD not in argv:
        return None
    index = argv.index(SCENARIO_GUARD)
    directory, check_list, request = argv[index + 2:index + 5]
    checks = {}
    for line in check_list.splitlines():
        digest, name = line.split('  ', 1)
        checks[name] = digest
    return SimpleNamespace(sudo=argv[:2] == ['sudo', '-n'], directory=directory, checks=checks,
                           request_path=request or None, launch=argv[index + 5:])


# adapter: may change in Phases 5-7
class ScenarioShell:
    """Keeps uploaded ``files`` ({remote path: bytes}) and every call; a guarded launch runs only on a match.

    ``reply(launch, input, label)`` returns ``(returncode, stdout)`` for a launch whose
    files match (default: exit 0 and an empty JSON object). Any other argv goes to
    ``handler(argv, label, input)``, and without one it is a test error. A run call keeps
    its ssh ``timeout`` too.
    """

    def __init__(self, reply=None, handler=None):
        self.files = {}
        self.calls = []
        self.reply = reply or (lambda launch, input, label: (0, b'{}\n'))
        self.handler = handler

    def upload(self, path, contents, label):
        self.calls.append(SimpleNamespace(kind='upload', argv=None, label=label, input=bytes(contents),
                                          options={'path': str(path)}))
        self.files[str(path)] = bytes(contents)

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        self.calls.append(SimpleNamespace(kind='run', argv=list(argv), label=label, input=input, timeout=timeout,
                                          options=options))
        guarded = split_guarded(argv)
        if guarded is None:
            if self.handler is None:
                raise AssertionError(f'unexpected DUT command: {list(argv)!r}')
            returncode, stdout = self.handler(argv, label, input)
        elif not all(self._matches(guarded.directory + '/' + name, digest) for name, digest in guarded.checks.items()):
            returncode, stdout = 97, b''
        else:
            returncode, stdout = self.reply(guarded.launch, input, label)
        if check and returncode:
            raise Failure(f'{label}: exit {returncode}')
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=b'')

    def _matches(self, path, digest):
        contents = self.files.get(path)
        return contents is not None and hashlib.sha256(contents).hexdigest() == digest

    def uploads(self):
        return [call for call in self.calls if call.kind == 'upload']

    def runs(self):
        return [call for call in self.calls if call.kind == 'run']
