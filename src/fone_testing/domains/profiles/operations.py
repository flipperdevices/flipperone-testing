import json
import os
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


class Profiles(Component):
    @step('Exercise shipped profile tools against an isolated filesystem containing the real stock root')
    def observe(self, action):
        ctx = self.context
        request = {'action': action}
        if action == 'linux-update':
            request['build'] = os.environ.get('FO_TEST_LINUX_UPDATE_BUILD')
            if not request['build']:
                raise Failure('FO_TEST_LINUX_UPDATE_BUILD must select the real newer rootfs build to test')
        if ctx.remaining(1100) < 1100:
            raise Failure('Profile lifecycle needs 1100 seconds remaining; run it alone with --system-timeout-seconds 1200')
        token = uuid.uuid4().hex[:12]
        remote = ctx.remote + '/profile-features-' + token + '.py'
        ctx.shell.upload(remote, (AGENTS_ROOT / 'profile_features.py').read_bytes(), 'profiles-upload-' + token)
        try:
            response = ctx.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                                      'timeout', '--kill-after=75', '900', 'python3', remote],
                                     'profiles-' + token, input=json.dumps(request).encode(),
                                     timeout=1000, check=False)
            try:
                result = json.loads(response.stdout.decode().strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise Failure('Profile scenario did not return a structured observation; inspect helper cleanup') from None
            self.attach('Profile scenario: ' + action, result)
            if response.returncode or result.get('ok') is not True:
                raise Failure('Profile scenario failed: ' + str(result.get('error', 'unknown error')))
            return result['observation']
        finally:
            ctx.shell.run(['rm', '-f', remote], 'profiles-remove-helper-' + token, timeout=10)
