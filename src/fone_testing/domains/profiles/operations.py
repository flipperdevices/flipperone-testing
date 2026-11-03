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
            candidate = getattr(ctx, 'candidate', None)
            if isinstance(candidate, dict) and isinstance(candidate.get('linux'), dict):
                expected = getattr(ctx, 'expected', None)
                request['build'] = expected.get('BUILD_ID') if isinstance(expected, dict) else None
                if not request['build']:
                    raise Failure('Selected Linux candidate has no expected BUILD_ID for its update scenario')
            else:
                request['build'] = os.environ.get('FO_TEST_LINUX_UPDATE_BUILD')
            if not request['build']:
                raise Failure('FO_TEST_LINUX_UPDATE_BUILD must select the real newer rootfs build to test')
            request['source_build'] = os.environ.get('FO_TEST_LINUX_UPDATE_SOURCE_BUILD') or None
        remote_budget, ssh_budget, admission = ((1700, 1800, 1900) if action == 'linux-update'
                                                else (900, 1000, 1100))
        if ctx.remaining(admission) < admission:
            raise Failure(f'{action} needs {admission} seconds remaining; increase the test execution budget')
        token = uuid.uuid4().hex[:12]
        remote = ctx.remote + '/profile-features-' + token + '.py'
        ctx.shell.upload(remote, (AGENTS_ROOT / 'profile_features.py').read_bytes(), 'profiles-upload-' + token)
        try:
            response = ctx.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                                      'timeout', '--kill-after=75', str(remote_budget), 'python3', remote],
                                     'profiles-' + token, input=json.dumps(request).encode(),
                                     timeout=ssh_budget, check=False)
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
