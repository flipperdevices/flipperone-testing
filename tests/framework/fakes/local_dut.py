"""The DUT is this machine: a local ``sh`` hop in place of SSH, for framework pins.

Everything here is adapter code: how today's host code is reached (the transport class,
the context construction). Each block starts with ``# adapter: may change in Phases 4-7``.
The fake ``sudo`` is frozen contract and lives in tests/framework/fakes/frozen/sudo_shim.py.

Every other Ssh method stays inherited, so the real ``Commands.run``/``transfer``
write ``<label>.log`` files into ``ctx.output`` exactly as they do on the bench.
"""
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

from fone_testing.infrastructure.transports.commands import Ssh
from fone_testing.pytest_plugin.reporting import Reporting
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.context import RunContext


# adapter: may change in Phases 4-7
class LocalShell(Ssh):
    """Ssh whose hop is ``sh -c`` on this machine; ``history`` keeps every command string."""

    def __init__(self, context):
        super().__init__(context)
        self.history = []

    def _argv(self, command):
        self.history.append(command)
        return ['sh', '-c', command]

    def _via(self):
        return 'local sh'


# adapter: may change in Phases 4-7
class RecordingReporting(Reporting):
    """Reporting with no Allure output that keeps every text a report step or attachment would carry.

    ``recorded`` holds the titles, step parameters, late step facts and attachment
    names and contents, as given (the canary of a leak pin survives sanitizing
    unchanged, so what is given is what would be written). Secrets registered with
    the sanitizer are not report content and are not recorded.
    """

    def __init__(self, sanitizer):
        super().__init__(sanitizer, enabled=False)
        self.recorded = []

    def _keep(self, *values):
        self.recorded.extend(json.dumps(value, default=str, ensure_ascii=False) for value in values)

    def step(self, title):
        self._keep(title)
        return super().step(title)

    @contextmanager
    def command_step(self, title, parameters):
        self._keep(title, parameters)
        with super().command_step(title, parameters) as add:
            def keep_and_add(name, value):
                self._keep({name: value})
                add(name, value)
            yield keep_and_add

    def attach_json(self, name, value):
        self._keep(name, value)
        super().attach_json(name, value)

    def attach_text(self, name, text):
        self._keep(name, text)
        super().attach_text(name, text)

    def attach(self, name, content, mime='text/plain'):
        self._keep(name, content.decode('utf-8', 'replace') if isinstance(content, bytes) else content)
        super().attach(name, content, mime)


# adapter: may change in Phases 4-7
def reported_text(ctx):
    """Every text the context's reporting would have put into the report, one string per item."""
    return list(ctx.reporting.recorded)


# adapter: may change in Phases 4-7
def local_context(output, remote, *bin_dirs, factory=RunContext, args=None):
    """A context whose DUT is this machine: LocalShell, a fixed test lease, shims first on PATH."""
    ctx = factory(args or SimpleNamespace(output=output, started_at=None, timeout_seconds=900))
    ctx.reporting = RecordingReporting(Sanitizer())
    ctx.shell = LocalShell(ctx)
    ctx.remote = str(remote)
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    prefix = [str(Path(directory)) for directory in bin_dirs]
    ctx.env['PATH'] = ':'.join([*prefix, ctx.env.get('PATH', '')])
    # The DUT's GNU tar writes no AppleDouble '._' members; macOS bsdtar would add them for
    # files carrying extended attributes (com.apple.provenance) unless this is set.
    ctx.env['COPYFILE_DISABLE'] = '1'
    return ctx
