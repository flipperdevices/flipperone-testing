import json
import os
import re
import tempfile
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


def parse_listing(text):
    # Contract used by flipctl-slint a8efa4a boot::parse_listing. Unlike UI's
    # best-effort listing, a test rejects a malformed profile row explicitly.
    started = False
    profiles = []
    for line in text.splitlines():
        line = line.strip()
        if not started:
            started = line.startswith('NAME')
            continue
        if not line:
            continue
        columns = re.split(r'\s{2,}', line)
        booted = len(columns) > 1 and columns[1] == '<- booted'
        base = 2 if booted else 1
        if len(columns) <= base or columns[base] != 'profile':
            if re.search(r'(?:^|\s)profile(?:\s|$)', line):
                raise ValueError('Malformed product profile row')
            continue  # Stocks/snapshots are not bootable product profiles.
        if len(columns) <= base + 3 or not columns[0].startswith('@') or not columns[base + 1].isdigit():
            raise ValueError('Malformed product profile row')
        profiles.append({'name': columns[0], 'booted': booted, 'id': columns[base + 1]})
    if not started or not profiles or len({p['name'] for p in profiles}) != len(profiles):
        raise ValueError('Missing or ambiguous product profile catalog')
    if sum(p['booted'] for p in profiles) != 1:
        raise ValueError('Expected exactly one booted product profile')
    return profiles


def entry_profile(entry):
    options = entry.get('fields', {}).get('options', [])
    if len(options) != 1:
        return None
    found = re.findall(r'(?:^|\s)rootflags=([^\s]+)', options[0])
    if len(found) != 1:
        return None
    roots = re.findall(r'(?:^|,)subvol=/?(@[^,\s]+)', found[0])
    return roots[0] if len(roots) == 1 else None


# Both scenarios use the shipped tools on a disposable filesystem seeded with the real stock root.
SCENARIOS = {
    'profile-lifecycle': 'Create, snapshot, rename, restore and delete a profile on a disposable filesystem',
    'linux-update': 'Update a profile to the selected Linux build and roll it back on a disposable filesystem',
}


class Profiles(Component):
    def observe(self, action):
        """Run one shipped profile-tool scenario on the DUT and return its observation."""
        if action not in SCENARIOS:
            raise ValueError('Unknown profile scenario')
        with self.step(SCENARIOS[action]):
            return self._observe(action)

    def _observe(self, action):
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
        with self.step('Upload the scenario helper to the DUT'):
            ctx.shell.upload(remote, (AGENTS_ROOT / 'profile_features.py').read_bytes(), 'profiles-upload-' + token)
        try:
            with self.step('Run the scenario on the DUT in a private mount namespace'):
                response = ctx.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                                          'timeout', '--kill-after=75', str(remote_budget), 'python3', remote],
                                         'profiles-' + token, input=json.dumps(request).encode(),
                                         timeout=ssh_budget, check=False)
                # Without a reply the helper's own cleanup on the DUT is unconfirmed.
                result = json_reply(response.stdout, 'profiles-' + token)
                self.attach('Profile scenario: ' + action, result)
                self.replay(result.get('steps'))
                if response.returncode or result.get('ok') is not True:
                    raise Failure('Profile scenario failed: ' + str(result.get('error', 'unknown error')))
            return result['observation']
        finally:
            with self.step('Remove the scenario helper from the DUT'):
                ctx.shell.run(['rm', '-f', remote], 'profiles-remove-helper-' + token, timeout=10)

    @step('Read the booted product profile, catalog and boot entries')
    def snapshot(self):
        source = (AGENTS_ROOT / 'profiles.py').read_text()
        response = self.context.shell.run(['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                                           'python3', '-c', source], 'product-profiles', timeout=60,
                                          script='profiles.py')
        value = json_reply(response.stdout, 'product-profiles')
        value['profiles'] = parse_listing(value['listing'])
        self.attach('Product profile catalog and boot entries', value)
        return value


    @step('Install the shipped Router profile for the running Linux build if missing')
    def ensure_router(self):
        if any(row['name'] == '@Router' for row in self.snapshot()['profiles']):
            return

        from fone_testing.domains.firmware.candidates import download_archive
        from .media_stock import profile_stock_pack

        ctx = self.context
        build = str(ctx.expected.get('BUILD_ID') or '')
        pack = profile_stock_pack('Router', build)
        remote = f'{ctx.remote}/Router_{build}_stock_inc_pack.zst'
        try:
            with tempfile.TemporaryDirectory() as directory:
                archive = download_archive({**pack, 'size_bytes': pack['size']}, directory)
                ctx.shell.upload(remote, archive.read_bytes(), 'upload-router-stock')
            source = (AGENTS_ROOT / 'profiles.py').read_text()
            reply = ctx.shell.run(
                ['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                 'python3', '-c', source, 'install-router'],
                'install-router-profile', input=json.dumps({'pack': pack, 'archive': remote}).encode(),
                timeout=180, check=False, script='profiles.py',
            )
            result = json_reply(reply.stdout, 'install-router-profile')
            if reply.returncode or result.get('status') != 'passed':
                raise Failure('Router profile installation failed: ' + str(result.get('error', 'unknown error')))
            self.attach('Router profile installation', result['value'])
        finally:
            ctx.shell.run(['rm', '-f', remote], 'remove-router-stock-upload', timeout=15)

    def scenario(self, kind, *, media_smoke=False):
        from .lifecycle import profile_scenario
        return profile_scenario(self.context, kind, media_smoke=media_smoke)

    @step('Create a live user update scenario from the selected release build')
    def user_update(self, source_build, target_build):
        from .user_update import user_update_scenario
        return user_update_scenario(self.context, source_build, target_build)
