"""Execution resources for one existing DUT lease, independent of a test profile."""
import os
from pathlib import Path
import time
import uuid

from fo_testing.infrastructure.transports.commands import Commands, Ssh
from fo_testing.runtime.deadlines import remaining


class RunContext:
    def __init__(self, args):
        self.args = args
        self.output = Path(args.output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.started = float(args.started_at or time.time())
        self.deadline = self.started + args.timeout_seconds
        self.secrets = []
        self.network = None
        self.remote_created = False
        self.remote = '/var/tmp/fo-nightly-' + uuid.uuid4().hex[:12]
        self.run_id = self.remote.rsplit('-', 1)[1]
        self.env = os.environ.copy()
        self.env['PYTHONUNBUFFERED'] = '1'
        self.known_hosts = self.output / '.known_hosts'
        self.current_phase = 'setup'
        self.reporting = None
        self.commands = Commands(self)
        self.shell = Ssh(self)
        from fo_testing.runtime.dut import Dut
        self.dut = Dut(self)

    def remaining(self, cap):
        return remaining(self.deadline, cap)
