"""Explicit SSH connection for baseline and selected live user-update cases."""
import os
from pathlib import Path

from fone_testing.infrastructure.transports.commands import check_ssh_target
from fone_testing.infrastructure.transports.local_ssh import LocalSsh
from fone_testing.runtime.context import RunContext
from fone_testing.runtime.errors import Failure


class LocalDut(RunContext):
    def connect(self, host, username, port, identity=None):
        check_ssh_target(host, username)
        if not 1 <= port <= 65535:
            raise Failure('Invalid local DUT SSH port')
        if identity and not Path(identity).is_file():
            raise Failure('DUT SSH identity file is missing')
        self.resources.network = {'address': host, 'username': username, 'port': port}
        self.resources.shell = LocalSsh(self.resources, password=os.environ.get('FONE_DUT_PASSWORD'), identity=identity)
        self.resources.shell.prepare()
        observed = self.dut.linux.identity('baseline-start')
        self.expected = observed.as_dict()
        if not observed.build_id or not observed.kernel or not observed.profile:
            raise Failure('Local DUT Linux identity is incomplete')
        self.resources.reporting.attach_json('Baseline runtime', {
            'connection': 'direct-ssh', 'identity': self.expected,
            'expectation': 'Observed start-of-run identity; firmware selection is not performed',
        })

    def close(self):
        if isinstance(self.resources.shell, LocalSsh):
            self.resources.shell.close()
