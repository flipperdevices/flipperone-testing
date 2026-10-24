"""DUT adapter using the suite's existing, Ethernet-based SSH lease."""
from dataclasses import asdict
import json
from pathlib import Path
import shlex
import uuid

from nightly.run import Failure, write_json


class WifiClient:
    def __init__(self, suite):
        self.suite = suite
        self.uploaded = False
        self.sequence = 0
        self.id = uuid.uuid4().hex[:8]

    def connect(self, router, *aps):
        suite = self.suite
        if not 1 <= len(aps) <= 8:
            raise ValueError('A Wi-Fi scenario needs 1..8 owned APs')
        for ap in aps:
            router._owned(ap)
        if not self.uploaded:
            script = Path(__file__).with_name('dut_client.py').read_bytes()
            suite.ssh('umask 077; mkdir -p ' + shlex.quote(suite.remote) + '; cat > ' +
                      shlex.quote(suite.remote + '/wifi_client.py'), 'wifi-upload', input=script)
            self.uploaded = True
        router.renew()
        self.sequence += 1
        label = f'wifi-{self.id}-{self.sequence}'
        request = {'gateway': router.info['gateway'], 'subnet': router.info['subnet'],
                   'aps': [asdict(ap) for ap in aps]}
        response = suite.ssh(shlex.join(['sudo', '-n', 'python3', suite.remote + '/wifi_client.py']),
                             label, input=json.dumps(request).encode(), timeout=min(240, 100 * len(aps) + 45), check=False)
        try:
            result = json.loads(response.stdout.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Failure('DUT did not return a structured Wi-Fi result; cleanup watchdogs remain armed') from None
        write_json(suite.output / (label + '.json'), result)
        if suite.reporting:
            suite.reporting.attach_json('Wi-Fi connection result', result)
        if response.returncode or result.get('status') != 'passed':
            raise Failure('Wi-Fi scenario failed: ' + result.get('error', 'DUT helper failed'))
        return result
