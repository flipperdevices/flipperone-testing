"""Run each product scenario independently on the prepared Linux device."""
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure


# One scenario file per action: (file, the title that names the scenario, the request keys it reads).
SCENARIOS = {
    'ipc': ('flipctl_ipc', 'Ping the running FlipCTL service over its desktop IPC socket', ()),
    'frame': ('flipctl_frame', 'Read one rendered frame from the FlipCTL remote panel', ('port',)),
    'apps-remove': ('apps_remove', 'Discover and uninstall a test-owned user app through the app manager', ('port',)),
    'apps-unknown': ('apps_unknown', 'Request run and uninstall of an unknown app through the app manager',
                     ('port',)),
    'apps-lifecycle': ('apps_lifecycle',
                       'Install, launch, close and uninstall the Hello app in an isolated FlipCTL instance', ()),
    'mediabox': ('mediabox_service',
                 'Observe Kodi running in the TV Media Box profile, stop its service and start it again', ()),
}


class HelloAppCloseTimeout(Failure):
    """The isolated Hello World app stayed alive after Close and then cleaned up."""


class Applications(Component):
    def observe(self, action, port=8899):
        """Run one shipped application scenario on the DUT and return its observation."""
        if action not in SCENARIOS:
            raise ValueError('Unknown application scenario')
        name, title, keys = SCENARIOS[action]
        with self.step(title):
            ctx = self.context
            if ctx.remaining(260) < 260:
                raise Failure('Application scenario needs 260 seconds remaining in --system-timeout-seconds')
            token = uuid.uuid4().hex[:12]
            with self.step('Run the scenario on the DUT'):
                # The file is the scenario; the request carries only its inputs.
                inputs = {'port': port}
                reply = ctx.dut.scenarios.run(
                    name, 'run', {key: inputs[key] for key in keys}, label='applications-' + token, timeout=220,
                    budget=180, kill_after=30, envelope=True, attach='Application scenario: ' + action,
                    failure='Application scenario failed: {error}',
                    errors={'hello_app_close_timeout': HelloAppCloseTimeout} if action == 'apps-lifecycle' else None)
            return reply['value']
