"""Mutable connection, deadlines and command evidence shared by device adapters."""
import os
from pathlib import Path
import time
import uuid
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fone_testing.pytest_plugin.reporting import Reporting

from fone_testing.infrastructure.transports.commands import Commands, Ssh
from fone_testing.runtime.deadlines import remaining


class DeviceResources:
    def __init__(self, *, output: str | Path, timeout_seconds: float, started_at: float | None = None):
        self.output: Path = Path(output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.started: float = float(started_at or time.time())
        self.deadline: float = self.started + timeout_seconds
        self.secrets: list[str] = []
        self.network: dict[str, Any] | None = None
        self.runtime_state: str | None = None
        self.quarantined: str | None = None
        self.interrupted: bool = False
        self.crash_guard = None
        self.cleanup_active: bool = False
        self.ssh_strict_host_keys: bool = False
        self.remote_evidence_excludes: set[str] = set()
        self.remote_created: bool = False
        self.remote: str = '/var/tmp/fone-nightly-' + uuid.uuid4().hex[:12]
        self.run_id: str = self.remote.rsplit('-', 1)[1]
        self.env: dict[str, str] = os.environ.copy()
        self.env['PYTHONUNBUFFERED'] = '1'
        self.known_hosts: Path = self.output / '.known_hosts'
        self.current_phase: str = 'setup'
        self.reporting: Reporting | None = None
        self.commands: Commands = Commands(self)
        self.shell: Ssh = Ssh(self)

    def remaining(self, cap: float) -> float:
        return remaining(self.deadline, cap)
