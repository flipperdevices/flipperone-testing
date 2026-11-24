"""Run each product scenario independently on the prepared Linux device."""
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure


# One helper run performs a whole scenario on the DUT; its title names that scenario.
SCENARIOS = {
    'ipc': 'Ping the running FlipCTL service over its desktop IPC socket',
    'frame': 'Read one rendered frame from the FlipCTL remote panel',
    'apps-remove': 'Discover and uninstall a test-owned user app through the app manager',
    'apps-unknown': 'Request run and uninstall of an unknown app through the app manager',
    'apps-lifecycle': 'Install, launch, close and uninstall the Hello app in an isolated FlipCTL instance',
    'mediabox': 'Observe Kodi running in the TV Media Box profile, stop its service and start it again',
}


class HelloAppCloseTimeout(Failure):
    """The isolated Hello World app stayed alive after Close and then cleaned up."""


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
            with self.step('Run the scenario on the DUT'):
                # The file reads the scenario from the request; argv carries it too, so the report names it.
                code, result = ctx.dut.scenarios.run('product_features', action, {'action': action, 'port': port},
                                                     label='applications-' + token, timeout=220,
                                                     budget=180, kill_after=30)
                self.attach('Application scenario: ' + action, result)
                self.replay(result.get('steps'))
                if code or result.get('ok') is not True:
                    if (action == 'apps-lifecycle' and code == 1 and result.get('ok') is False
                            and result.get('error_code') == 'hello_app_close_timeout'
                            and not result.get('diagnostics', {}).get('cleanup_error')):
                        raise HelloAppCloseTimeout(result['error'])
                    raise Failure('Application scenario failed: ' + str(result.get('error', 'unknown error')))
            return result['observation']
