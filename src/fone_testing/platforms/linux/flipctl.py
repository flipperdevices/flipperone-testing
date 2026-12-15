"""Flipctl operations over the DUT's SSH connection; no product verdicts."""
from dataclasses import dataclass
import json

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure, ProtocolError
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step


@dataclass(frozen=True)
class IpcReply:
    reply: str
    service_active: str


@dataclass(frozen=True)
class PanelFrame:
    x: int
    y: int
    width: int
    height: int
    bytes: int
    sha256: str
    distinct_greys: int


class Flipctl(Component):
    def _call(self, operation: str, *, port: int = 8899, timeout: int = 20, **parameters):
        response = self.resources.shell.run(
            ['sudo', '-n', 'python3', '-c', (LINUX_REMOTE_ROOT / 'flipctl.py').read_text()],
            'flipctl-' + operation,
            input=json.dumps({'operation': operation, 'port': port, **parameters}).encode(),
            timeout=timeout, check=False, script='flipctl.py')
        reply = json_reply(response.stdout, 'flipctl-' + operation)
        if response.returncode:
            error = ProtocolError if reply.get('error_type') == 'protocol' else Failure
            failure = error('Flipctl ' + operation + ': ' + str(reply.get('error', 'remote operation failed')))
            for note in reply.get('diagnostics', {}).get('cleanup_errors', []):
                failure.add_note(str(note))
            self.attach('Flipctl failure', reply)
            raise failure
        if 'result' not in reply:
            raise ProtocolError('Flipctl reply has no result')
        self.attach('Flipctl ' + operation, reply['result'])
        return reply['result']

    @step('Send a ping to the running Flipctl desktop IPC socket')
    def ping(self) -> IpcReply:
        return IpcReply(**self._call('ping'))

    @step('Read a rendered region from the Flipctl panel stream')
    def frame(self, *, port: int = 8899) -> PanelFrame:
        return PanelFrame(**self._call('frame', port=port))

    @step('Read installed applications from Flipctl')
    def installed_apps(self, *, port: int = 8899) -> list[dict]:
        return self._call('installed_apps', port=port)

    @step('Ask Flipctl to install an application')
    def install_app(self, path: str, *, port: int = 8899) -> dict:
        return self._call('install_app', path=path, port=port, timeout=100)

    @step('Ask Flipctl to run an application')
    def run_app(self, key: str, *, port: int = 8899) -> dict:
        return self._call('run_app', key=key, port=port)

    @step('Ask Flipctl to remove an application')
    def remove_app(self, key: str, *, port: int = 8899) -> dict:
        return self._call('remove_app', key=key, port=port)

    @step('Send a key press and release to Flipctl')
    def press_key(self, key: str, *, port: int = 8899) -> None:
        self._call('press_key', key=key, port=port)
