"""A fake DUT shell that answers the scenario guard from the files the host uploaded to it.

Everything here is adapter code: how today's runner builds its guarded launch. It may
change in Phases 5-7.
"""
from contextlib import contextmanager
import hashlib
import subprocess
from types import SimpleNamespace

from fone_testing.platforms.linux.scenarios import OUTPUT_WRAPPER, RESULT_READ, SCENARIO_GUARD
from fone_testing.runtime.errors import Failure

# What the deployed login shell prints before every command's output.
BANNER = b'Welcome to Flipper One (serial 0123456789abcdef)\n'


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
def split_output(argv):
    """``(result path, guarded parts)`` of a background start behind the output wrapper; None for any other argv."""
    argv = list(argv)
    if argv[:4] != ['sh', '-c', OUTPUT_WRAPPER, 'fone-scenario-output']:
        return None
    return argv[4], split_guarded(argv[5:])


# adapter: may change in Phases 5-7
class FakeProcess:
    """The local ssh of a background start; a test ends it by setting ``returncode``."""

    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired('background', timeout)
        return self.returncode


# adapter: may change in Phases 5-7
class ScenarioShell:
    """Keeps uploaded ``files`` ({remote path: bytes}) and every call; a guarded launch runs only on a match.

    ``reply(launch, input, label)`` returns ``(returncode, stdout)`` for a launch whose
    files match (default: exit 0 and an empty JSON object). Any other argv goes to
    ``handler(argv, label, input)``, and without one it is a test error. A run call keeps
    its ssh ``timeout`` too.

    A background start behind the output wrapper answers like the wrapper and the guard:
    96 when its result file is in ``files``, 97 while the files do not match, else
    ``start(launch, input, label, path, process)`` runs (it writes ``files[path]`` and may
    end ``process``). ``cat`` of a file and the read-and-remove call answer from ``files``
    after the banner; ``progress(path, process)`` runs before each ``cat``, as time passes
    on the DUT.
    """

    def __init__(self, reply=None, handler=None, start=None, progress=None):
        self.files = {}
        self.calls = []
        self.reply = reply or (lambda launch, input, label: (0, b'{}\n'))
        self.handler = handler
        self.start = start
        self.progress = progress
        self.processes = []

    def upload(self, path, contents, label):
        self.calls.append(SimpleNamespace(kind='upload', argv=None, label=label, input=bytes(contents),
                                          options={'path': str(path)}))
        self.files[str(path)] = bytes(contents)

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        self.calls.append(SimpleNamespace(kind='run', argv=list(argv), label=label, input=input, timeout=timeout,
                                          options=options))
        guarded = split_guarded(argv)
        if guarded is None and len(argv) == 2 and argv[0] == 'cat' and argv[1].endswith('.out'):
            if self.progress is not None:
                self.progress(argv[1], self.processes[-1])
            returncode, stdout = self._read(argv[1])
        elif guarded is None and argv[:4] == ['sh', '-c', RESULT_READ, 'fone-scenario-result'] and len(argv) == 5:
            returncode, stdout = self._read(argv[4])
            self.files.pop(argv[4], None)
        elif guarded is None:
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

    @contextmanager
    def background(self, argv, label, timeout, *, input=None, shown=None, via=()):
        self.calls.append(SimpleNamespace(kind='background', argv=list(argv), label=label, input=input,
                                          timeout=timeout, options={'shown': shown, 'via': via}))
        path, guarded = split_output(argv)
        process = FakeProcess()
        self.processes.append(process)
        if path in self.files:
            process.returncode = 96
        elif not all(self._matches(guarded.directory + '/' + name, digest) for name, digest in guarded.checks.items()):
            process.returncode = 97
        elif self.start is None:
            raise AssertionError(f'unexpected background start: {list(argv)!r}')
        else:
            self.start(guarded.launch, input, label, path, process)
        try:
            yield process
        finally:
            if process.returncode is None:
                process.returncode = -15

    def _read(self, path):
        contents = self.files.get(path)
        if contents is None:
            return 1, BANNER + b'cat: ' + path.encode() + b': No such file or directory\n'
        return 0, BANNER + contents

    def backgrounds(self):
        return [call for call in self.calls if call.kind == 'background']

    def _matches(self, path, digest):
        contents = self.files.get(path)
        return contents is not None and hashlib.sha256(contents).hexdigest() == digest

    def uploads(self):
        return [call for call in self.calls if call.kind == 'upload']

    def runs(self):
        return [call for call in self.calls if call.kind == 'run']
