"""Wi-Fi component; SSH framing and file transfer belong to the transport."""
from dataclasses import asdict, dataclass
import json
from fone_testing.runtime.paths import AGENTS_ROOT
import uuid

from fone_testing.runtime.steps import step
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure


@dataclass(frozen=True)
class WifiConnection:
    ssid: str
    security: str
    band: str
    bssid: str
    interface: str
    address: str
    channel: int
    seconds: float
    gateway_ping: str
    default_route_unchanged: bool


class WifiClient(Component):
    def __init__(self, context):
        super().__init__(context)
        self.uploaded = False
        self.sequence = 0
        self.id = uuid.uuid4().hex[:8]

    @step('Connect to the requested Wi-Fi network and measure connectivity')
    def connect(self, ap):
        return self._scenario(ap)[0]

    @step('Switch between the requested Wi-Fi networks and measure each connection')
    def switch(self, *aps):
        return self._scenario(*aps)

    def _scenario(self, *aps):
        ctx = self.context
        if not 1 <= len(aps) <= 8:
            raise ValueError('A Wi-Fi scenario needs 1..8 owned APs')
        router = getattr(aps[0], '_controller', None)
        if router is None:
            raise ValueError('Access point has no active controller')
        for ap in aps:
            router._owned(ap)
        self.attach('Requested Wi-Fi connections', [router._public_settings(ap) for ap in aps])
        if not self.uploaded:
            script = (AGENTS_ROOT / 'wifi.py').read_bytes()
            with self.step('Upload the bounded Wi-Fi scenario runner'):
                ctx.shell.upload(ctx.remote + '/wifi_client.py', script, 'wifi-upload')
            self.uploaded = True
        router.renew()
        self.sequence += 1
        label = f'wifi-{self.id}-{self.sequence}'
        request = {'gateway': router.info['gateway'], 'subnet': router.info['subnet'],
                   'aps': [asdict(ap) for ap in aps]}
        with self.step('Join each requested network on the DUT, ping its gateway and restore the Wi-Fi settings'):
            response = ctx.shell.run(['sudo', '-n', 'python3', ctx.remote + '/wifi_client.py'],
                label, input=json.dumps(request).encode(), timeout=240, check=False)
            try:
                result = json.loads(response.stdout.decode().strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise Failure('DUT did not return a structured Wi-Fi result; cleanup watchdogs remain armed') from None
            write_json(ctx.output / (label + '.json'), result)
            self.attach('Wi-Fi connections and restoration', result)
            if response.returncode or result.get('status') != 'passed':
                raise Failure('Wi-Fi scenario failed: ' + result.get('error', 'DUT helper failed'))
        with self.step('Verify reported restoration of the DUT Wi-Fi settings'):
            restoration = result.get('restoration')
            if (not isinstance(restoration, dict)
                    or restoration.get('temporary_profiles_removed') != len(aps)
                    or restoration.get('radio') not in ('enabled', 'disabled')
                    or restoration.get('autoconnect') not in ('yes', 'no')):
                raise Failure('DUT did not confirm complete Wi-Fi restoration')
            self.attach('Restored DUT Wi-Fi state', restoration)
        return tuple(WifiConnection(**row) for row in result['connections'])
