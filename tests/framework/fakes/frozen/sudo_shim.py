"""Frozen: the fake ``sudo`` of the local DUT (see the package docstring)."""
from pathlib import Path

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
