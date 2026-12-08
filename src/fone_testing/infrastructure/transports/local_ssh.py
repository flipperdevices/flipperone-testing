"""SSH access to an explicitly selected local DUT without a lab lease."""
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from fone_testing.runtime.resources import DeviceResources

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from fone_testing.infrastructure.transports.commands import Ssh
from fone_testing.runtime.errors import Failure, require_available


class LocalSsh(Ssh):
    def __init__(self, resources: DeviceResources, *, password=None, identity=None):
        super().__init__(resources)
        self.password = password
        self.identity = identity
        self.private = None
        self.host_key = None
        self.plink = None

    def prepare(self):
        ctx = self.resources
        require_available(ctx)
        if self.password is not None:
            ctx.secrets.append(self.password)
            ctx.reporting.register_secret(self.password)
        if os.name != 'nt' or self.password is None:
            if self.password is not None:
                if not shutil.which('sshpass'):
                    raise Failure('Password authentication requires sshpass on Linux')
                ctx.network['password'] = self.password
            return
        self.plink = shutil.which('plink')
        if not self.plink:
            raise Failure('Password authentication on Windows requires PuTTY plink on PATH')
        network = ctx.network
        # OpenSSH pins the key before authentication. Disable all authentication
        # methods for this probe; the following PuTTY connection checks that key.
        argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new',
                '-o', 'UserKnownHostsFile=' + str(ctx.known_hosts), '-o', 'ConnectTimeout=5',
                '-o', 'KexAlgorithms=curve25519-sha256', '-o', 'PubkeyAuthentication=no',
                '-o', 'PasswordAuthentication=no', '-o', 'KbdInteractiveAuthentication=no',
                '-p', str(network['port']), network['username'] + '@' + network['address'], 'true']
        # This is a pre-authentication probe, so exit 255 is expected. It must not
        # be classified as loss of an already established product connection.
        subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       env=ctx.env, timeout=ctx.remaining(12))
        if not ctx.known_hosts.is_file():
            raise Failure('Could not read the DUT SSH host key; verify SSH reachability')
        keys = [line.split()[2] for line in ctx.known_hosts.read_text().splitlines()
                if line and not line.startswith('#')]
        if len(keys) != 1:
            raise Failure('Expected one pinned DUT SSH host key')
        self.host_key = 'SHA256:' + base64.b64encode(
            hashlib.sha256(base64.b64decode(keys[0])).digest()).decode().rstrip('=')
        self.private = tempfile.TemporaryDirectory(prefix='fone-dut-ssh-')
        secret = Path(self.private.name) / 'password'
        with secret.open('x', encoding='utf-8') as stream:
            secret.chmod(0o600)
            stream.write(self.password + '\n')

    def _argv(self, command):
        if not self.plink:
            argv = super()._argv(command)
            if self.identity:
                position = argv.index('ssh') + 1
                argv[position:position] = ['-i', str(self.identity)]
            return argv
        network = self.resources.network
        if not re.fullmatch(r'SHA256:[A-Za-z0-9+/]+', self.host_key or '') or self.private is None:
            raise Failure('Local SSH connection has not been prepared')
        return [self.plink, '-ssh', '-batch', '-no-antispoof', '-hostkey', self.host_key,
                '-P', str(network['port']), '-l', network['username'], '-pwfile',
                str(Path(self.private.name) / 'password'), network['address'], command]

    def _via(self):
        if not self.plink:
            return super()._via()
        network = self.resources.network
        port = int(network.get('port', 22))
        return 'plink ' + network['username'] + '@' + network['address'] + ('' if port == 22 else f' -P {port}')

    def close(self):
        if self.private is not None:
            self.private.cleanup()
            self.private = None
