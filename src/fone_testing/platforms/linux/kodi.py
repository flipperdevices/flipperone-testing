"""Kodi JSON-RPC on the device; playback scenarios belong to tests."""
import json
from fone_testing.runtime.errors import ProtocolError
from fone_testing.runtime.component import Component
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step


class Kodi(Component):
    @step('Send Kodi JSON-RPC method {method}')
    def rpc(self, method: str, **params):
        response = self.resources.shell.run(
            ['python3', '-c', (LINUX_REMOTE_ROOT / 'kodi_rpc.py').read_text()],
            'kodi-' + method, input=json.dumps({'method': method, 'params': params}).encode(),
            timeout=10, script='kodi_rpc.py')
        try:
            return json.loads(response.stdout.decode().strip().splitlines()[-1])
        except (ValueError, IndexError) as error:
            raise ProtocolError('kodi-' + method + ': the last line of output is not valid JSON') from error
