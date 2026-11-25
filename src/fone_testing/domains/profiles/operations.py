import os
import re
import uuid

from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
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
# One scenario file per action: (file, the title that names the scenario).
SCENARIOS = {
    'profile-lifecycle': ('profile_tools_lifecycle',
                          'Create, snapshot, rename, restore and delete a profile on a disposable filesystem'),
    'linux-update': ('linux_update',
                     'Update a profile to the selected Linux build and roll it back on a disposable filesystem'),
}


class Profiles(Component):
    def observe(self, action):
        """Run one shipped profile-tool scenario on the DUT and return its observation."""
        if action not in SCENARIOS:
            raise ValueError('Unknown profile scenario')
        with self.step(SCENARIOS[action][1]):
            return self._observe(action)

    def _observe(self, action):
        ctx = self.context
        request = {}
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
        with self.step('Run the scenario on the DUT in a private mount namespace'):
            # The file is the scenario; the request carries only its inputs. Without a reply the
            # scenario's own cleanup on the DUT is unconfirmed.
            reply = ctx.dut.scenarios.run(SCENARIOS[action][0], 'run', request, label='profiles-' + token,
                                          timeout=ssh_budget, private_mount=True, budget=remote_budget, kill_after=75,
                                          envelope=True, attach='Profile scenario: ' + action,
                                          failure='Profile scenario failed: {error}')
        return reply['value']

    @step('Read the booted product profile, catalog and boot entries')
    def snapshot(self):
        value = self.context.dut.scenarios.run('profiles', 'catalog', label='product-profiles', timeout=60,
                                               private_mount=True, envelope=True)['value']
        value['profiles'] = parse_listing(value['listing'])
        self.attach('Product profile catalog and boot entries', value)
        return value


    def scenario(self, kind, *, media_smoke=False):
        from .lifecycle import profile_scenario
        return profile_scenario(self.context, kind, media_smoke=media_smoke)

    @step('Create a live user update scenario from the selected release build')
    def user_update(self, source_build, target_build):
        from .user_update import user_update_scenario
        return user_update_scenario(self.context, source_build, target_build)
