"""Run each product scenario independently on the prepared Linux device."""
import json
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


class Applications(Component):
    @step('Exercise the selected shipped application behavior and collect its observation')
    def observe(self, action, port=8899):
        ctx = self.context
        if ctx.remaining(260) < 260:
            raise Failure('Application scenario needs 260 seconds remaining in --system-timeout-seconds')
        token = uuid.uuid4().hex[:12]
        remote = ctx.remote + '/product-features-' + token + '.py'
        ctx.shell.upload(remote, (AGENTS_ROOT / 'product_features.py').read_bytes(), 'applications-upload-' + token)
        try:
            response = ctx.shell.run(['sudo', '-n', 'timeout', '--kill-after=30', '180', 'python3', remote],
                                     'applications-' + token,
                                     input=json.dumps({'action': action, 'port': port}).encode(),
                                     timeout=220, check=False)
            try:
                result = json.loads(response.stdout.decode().strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise Failure('Application scenario did not return a structured observation') from None
            self.attach('Application scenario: ' + action, result)
            if response.returncode or result.get('ok') is not True:
                raise Failure('Application scenario failed: ' + str(result.get('error', 'unknown error')))
            return result['observation']
        finally:
            ctx.shell.run(['rm', '-f', remote], 'applications-remove-helper-' + token, timeout=10)
