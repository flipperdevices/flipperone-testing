"""A read-only baseline on an explicitly addressed DUT's current Linux runtime."""
import ipaddress
import os
from pathlib import Path
import re

from fone_testing.infrastructure.transports.local_ssh import LocalSsh
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure


class LocalDut(RunContext):
    def connect(self, host, username, port, identity=None):
        ipaddress.ip_address(host)
        if not re.fullmatch(r'[a-z_][a-z0-9_-]*', username) or not 1 <= port <= 65535:
            raise Failure('Invalid local DUT username or SSH port')
        if identity and not Path(identity).is_file():
            raise Failure('DUT SSH identity file is missing')
        self.network = {'address': host, 'username': username, 'port': port}
        self.shell = LocalSsh(self, password=os.environ.get('FONE_DUT_PASSWORD'), identity=identity)
        self.shell.prepare()
        observed = self.dut.linux.identity('baseline-start')
        self.expected = observed.as_dict()
        if not observed.build_id or not observed.kernel or not observed.profile:
            raise Failure('Local DUT Linux identity is incomplete')
        self.reporting.attach_json('Baseline runtime', {
            'connection': 'direct-ssh', 'identity': self.expected,
            'expectation': 'Observed start-of-run identity; firmware selection is not performed',
        })

    def close(self):
        if isinstance(self.shell, LocalSsh):
            self.shell.close()
