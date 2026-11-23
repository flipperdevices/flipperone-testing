"""The DUT is this machine: a local ``sh`` hop in place of SSH, for framework pins.

Two kinds of code live here and every block is marked:

- frozen contract: what gives a pin its meaning. Each block sits between
  ``# frozen-contract: begin <name>`` and ``# frozen-contract: end <name>``; a pin
  module holds the sha256 of every such segment, so changing one fails a pin test
  until that pin module is edited as well.
- adapter: how today's host code is reached (the transport class, the context
  construction). Each block starts with ``# adapter: may change in Phases 4-7``.

Every other Ssh method stays inherited, so the real ``Commands.run``/``transfer``
write ``<label>.log`` files into ``ctx.output`` exactly as they do on the bench.
"""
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


# frozen-contract: begin sudo-shim
SUDO_SHIM = """#!/bin/sh
# Fake sudo for framework pins: drop one leading -n and run the command as this user.
if [ "$1" = "-n" ]; then
    shift
fi
FONE_FAKE_SUDO=1
export FONE_FAKE_SUDO
exec "$@"
"""


def write_shims(directory):
    """Create an executable ``sudo`` shim in ``directory`` and return the directory."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    sudo = directory / 'sudo'
    sudo.write_text(SUDO_SHIM)
    sudo.chmod(0o755)
    return directory
# frozen-contract: end sudo-shim


# adapter: may change in Phases 4-7
def local_context(output, remote, *bin_dirs, factory=RunContext, args=None):
    """A context whose DUT is this machine: LocalShell, a fixed test lease, shims first on PATH."""
    ctx = factory(args or SimpleNamespace(output=output, started_at=None, timeout_seconds=900))
    ctx.reporting = Reporting(Sanitizer(), enabled=False)
    ctx.shell = LocalShell(ctx)
    ctx.remote = str(remote)
    ctx.network = {'address': '192.0.2.10', 'username': 'user'}
    prefix = [str(Path(directory)) for directory in bin_dirs]
    ctx.env['PATH'] = ':'.join([*prefix, ctx.env.get('PATH', '')])
    # The DUT's GNU tar writes no AppleDouble '._' members; macOS bsdtar would add them for
    # files carrying extended attributes (com.apple.provenance) unless this is set.
    ctx.env['COPYFILE_DISABLE'] = '1'
    return ctx
