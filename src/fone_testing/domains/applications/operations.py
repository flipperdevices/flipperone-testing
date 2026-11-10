"""Run each product scenario independently on the prepared Linux device."""
import json
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT


# One helper run performs a whole scenario on the DUT; its title names that scenario.
SCENARIOS = {
    'ipc': 'Ping the running FlipCTL service over its desktop IPC socket',
    'frame': 'Read one rendered frame from the FlipCTL remote panel',
    'apps-remove': 'Discover and uninstall a test-owned user app through the app manager',
    'apps-unknown': 'Request run and uninstall of an unknown app through the app manager',
    'apps-lifecycle': 'Install, launch, close and uninstall the Hello app in an isolated FlipCTL instance',
    'mediabox': 'Launch Kodi through MediaBox, observe it running and stop it',
}


class Applications(Component):
    def observe(self, action, port=8899):
        """Run one shipped application scenario on the DUT and return its observation."""
        if action not in SCENARIOS:
            raise ValueError('Unknown application scenario')
        with self.step(SCENARIOS[action]):
            ctx = self.context
            if ctx.remaining(260) < 260:
                raise Failure('Application scenario needs 260 seconds remaining in --system-timeout-seconds')
            token = uuid.uuid4().hex[:12]
            remote = ctx.remote + '/product-features-' + token + '.py'
            with self.step('Upload the scenario helper to the DUT'):
                ctx.shell.upload(remote, (AGENTS_ROOT / 'product_features.py').read_bytes(),
                                 'applications-upload-' + token)
            try:
                with self.step('Run the scenario on the DUT'):
                    response = ctx.shell.run(['sudo', '-n', 'timeout', '--kill-after=30', '180', 'python3', remote],
                                             'applications-' + token,
                                             input=json.dumps({'action': action, 'port': port}).encode(),
                                             timeout=220, check=False)
                    try:
                        result = json.loads(response.stdout.decode().strip().splitlines()[-1])
                    except (ValueError, IndexError):
                        raise Failure('Application scenario did not return a structured observation') from None
                    self.attach('Application scenario: ' + action, result)
                    self.replay(result.get('steps'))
                    if response.returncode or result.get('ok') is not True:
                        raise Failure('Application scenario failed: ' + str(result.get('error', 'unknown error')))
                return result['observation']
            finally:
                with self.step('Remove the scenario helper from the DUT'):
                    ctx.shell.run(['rm', '-f', remote], 'applications-remove-helper-' + token, timeout=10)
