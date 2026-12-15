"""Real product profiles, actual handovers, and verified restoration in a lease."""
from contextlib import contextmanager
from collections.abc import Iterator
import json
from pathlib import Path
import re
import time
import uuid

from fone_testing.platforms.linux.helpers import LinuxHelper
from fone_testing.runtime.component import Component
from fone_testing.sdk import Profile
from fone_testing.runtime.errors import ConnectionLost, Failure, require_available, cleanup_access
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step
from fone_testing.infrastructure.lab.client import Lab
from fone_testing.runtime.resources import DeviceResources

# fo-lab resets a CPU whose console stays silent for 5 s, and that cold boot starts the
# default profile instead of the requested one. So fo-lab is asked for the state only after
# the handover, which is watched without touching the DUT. Measured on the bench:
# boot-profile ends the SSH sessions 3-4 s after the request and the next profile shows its
# console login prompt 11-17 s later. Its SSH port opens up to 7 s before that prompt, so
# an open port is not the signal to go by.
HANDOVER_START = 60   # the running profile ends our SSH session within this
HANDOVER_FINISH = 60  # the next profile shows a console login prompt within this


LIVE_AGENT = Path(__file__).with_name('live_agent.py')

class ProfileScenario(Component):
    def __init__(self, resources: DeviceResources, kind: Profile, *, lab: Lab, media_smoke=False):
        require_available(resources)
        super().__init__(resources)
        self.lab = lab
        self.helper: LinuxHelper = LinuxHelper(resources)
        if not isinstance(kind, Profile):
            raise ValueError('Unknown shipped product profile')
        if media_smoke and kind is not Profile.MEDIA_BOX:
            raise ValueError(f'MediaBox smoke requires {Profile.MEDIA_BOX}')
        self.request = {'token': uuid.uuid4().hex, 'kind': kind.canonical}
        if media_smoke:
            self.request['media_smoke'] = True
        self.original = None
        self.target = None
        self.old_hosts = resources.known_hosts
        self.hosts = {}
        self.last = None
        self.mutated = False
        self.restored = None

    def _probe(self, action):
        if action not in ('preflight', 'runtime'):
            require_available(self.resources)
        label = 'profile-' + self.request['kind'].lower() + '-' + action
        timeout = 210 if action == 'create' and 'stock_pack' in self.request else 90
        # Finalization shares its remaining budget across handover and cleanup.
        reserve = 10 if self.resources.cleanup_active else timeout
        value = self.helper.run(
            LIVE_AGENT, self.request,
            arguments=('live', action), support_files=(LINUX_REMOTE_ROOT / 'profiles.py',),
            label=label, seconds=timeout - 5, timeout=timeout, reserve=reserve,
            mount_namespace=True, kill_after=3)
        if value['exit_code'] or value.get('status') != 'passed':
            raise Failure('Product profile ' + action + ': ' + str(value.get('error', value['exit_code'])))
        return value['value']

    def _await_handover(self):
        """Return once the running profile is gone and the next one shows its console login prompt."""
        shell = self.resources.shell
        with self.step(f'Hold an SSH session open until the handover ends it, at most {HANDOVER_START} s'):
            try:
                held = shell.run(['sleep', str(HANDOVER_START)], 'await-profile-handover',
                                 timeout=HANDOVER_START + 20, check=False)
            except ConnectionLost:
                held = None  # The expected outcome: the profile we were logged in to stopped.
            if held is not None and held.returncode == 0:
                raise Failure(f'The running profile was still up {HANDOVER_START} seconds after the boot request')
        self.lab.await_console_login(HANDOVER_FINISH)

    def _rediscover(self):
        self.lab.switch_runtime('linux')

    @step('Record the original root, shipped golden base, configuration and boot catalog')
    def begin(self):
        self.original = self._probe('preflight')
        self.request['kind'] = self.original['kind']
        self.request['original'] = self.original
        self.last = self.original['runtime']
        self.hosts[self.original['subvolume']['UUID']] = self.old_hosts
        return self.original

    @step('Create a new bootable product profile from its installed Flipper golden base')
    def create(self, *, media_clip=None):
        """Create the owned clone, staging a local clip for HDMI smoke if requested."""
        if self.request.get('media_smoke'):
            if not media_clip:
                raise ValueError('MediaBox requires a local smoke clip')
            if self.original['stock_subvolume'] is None:
                from fone_testing.infrastructure.builds.profile_stock import media_stock_pack
                self.request['stock_pack'] = media_stock_pack(self.original['media_build'])
                self.attach('MediaBox stock artifact', self.request['stock_pack'])
        remote_clip = None
        try:
            if self.request.get('media_smoke'):
                remote_clip = self.resources.remote + '/mediabox-' + self.request['token'] + '.mp4'
                self.request['media_clip'] = remote_clip
                with self.step('Stage the local H.264 clip in the original profile'):
                    self.resources.shell.upload(remote_clip, Path(media_clip).read_bytes(), 'mediabox-upload-clip')
            # A failed command can still leave a partial clone/sentinel. Always finalize.
            self.mutated = True
            self.target = self._probe('create')
            self.request['target_uuid'] = self.target['subvolume']['UUID']
            return self.target
        finally:
            if remote_clip is not None:
                with self.step('Remove the staged MediaBox clip'):
                    self.resources.shell.run(['rm', '-f', remote_clip], 'mediabox-remove-staged-clip', timeout=10)

    @step('Snapshot the running new profile as a real restore point')
    def snapshot(self):
        value = self._probe('seed')
        self.request.update(snapshot=value['snapshot'], snapshot_subvolume=value['snapshot_subvolume'])
        return value

    @step('Change configuration files and the running product hostname')
    def change(self):
        return self._probe('change')

    @step('Restore the saved snapshot into the stopped new product profile')
    def rollback(self):
        value = self._probe('rollback')
        self.target = value
        self.request['target_uuid'] = value['subvolume']['UUID']
        return value

    def _schedule_boot(self, name, *, cold):
        unit = 'fone-profile-' + uuid.uuid4().hex[:16]
        with self.step('Request the profile boot'):
            # A transient timer is allowed to fire up to a minute late unless told otherwise.
            self.resources.shell.run(['sudo', '-n', 'systemd-run', '--unit=' + unit, '--on-active=2s',
                                    '--timer-property=AccuracySec=100ms', 'boot-profile',
                                    *(['--no-pivot'] if cold else []), name],
                                   'request-profile-boot', timeout=15)

    def _select_hosts(self, subvolume):
        self.resources.known_hosts = self.hosts.setdefault(subvolume['UUID'],
            self.resources.output / ('.known_hosts-profile-' + subvolume['UUID']))

    @step('Boot product profile {name} and rediscover the leased DUT through its CPU console')
    def boot(self, name, subvolume, *, cold=False):
        require_available(self.resources)
        if not re.fullmatch(r'@[A-Za-z0-9_-]+', name):
            raise ValueError('Invalid profile boot target')
        if name not in (self.original['name'], self.original['name_new']):
            raise ValueError('Boot target is outside this profile scenario')
        prior = self.last or self._probe('runtime')
        self._schedule_boot(name, cold=cold)
        self._await_handover()
        # This state-only call uses MCU/probe/CPU UART independently of the old
        # SSH address. It neither installs a profile nor restores a baseline.
        self._rediscover()
        self._select_hosts(subvolume)
        with self.step('Read the running root, kernel and services over SSH'):
            observed = self._probe('runtime')
            self.last = observed
        with self.step('Verify the requested subvolume is mounted after a new boot'):
            if observed['fsroot'] != '/' + name or observed['profile']['subvolume'] != subvolume:
                raise Failure('Profile handover did not mount the requested subvolume identity')
            if observed['boot_id'] == prior['boot_id'] and observed['ssh_invocation'] == prior['ssh_invocation']:
                raise Failure('Profile handover did not produce a new kernel boot or SSH service invocation')
        with self.step('Wait for the profile default target and systemd startup to complete'):
            deadline = min(self.resources.deadline, time.time() + 60)
            while (observed['default_target_active'] != 'active'
                   or observed['system_running'] not in ('running', 'degraded')) and time.time() < deadline:
                time.sleep(2)
                observed = self.runtime()
        return observed

    @step('Read the running root, kernel and services again')
    def runtime(self):
        """The same observation boot() returns, for a profile that needs time to finish starting."""
        self.last = self._probe('runtime')
        return self.last

    @step('Return to the exact original root and verify protected profiles, boot catalog and cleanup')
    def restore(self):
        if not self.mutated:
            return None
        recovery = False
        try:
            active = self._probe('runtime')
        except Exception:
            recovery = True
            self.lab.switch_runtime('linux')
            # A recovery may have cold-booted the original root; keep that host's
            # trust file separate from all clones, including at a reused DHCP IP.
            report = json.loads((self.resources.output / 'runtime-linux.json').read_text())
            name = report.get('report', {}).get('versions', {}).get('linux', {}).get('profile')
            if '@' + str(name) == self.original['name']:
                self.resources.known_hosts = self.old_hosts
            elif '@' + str(name) == self.original['name_new'] and self.target is not None:
                self.resources.known_hosts = self.hosts.setdefault(self.target['subvolume']['UUID'],
                    self.resources.output / ('.known_hosts-profile-' + self.target['subvolume']['UUID']))
            else:
                raise Failure('Console recovery returned a profile outside this scenario')
            active = self._probe('runtime')
        if active['profile']['subvolume'] != self.original['subvolume'] or active['fsroot'] != '/' + self.original['name']:
            active = self.boot(self.original['name'], self.original['subvolume'])
        sentinel = 'original-' + self.request['token'] + '\n'
        if active['origin_sentinel'] != sentinel:
            raise Failure('Original profile sentinel did not survive the profile scenario')
        value = self._probe('cleanup')
        self.resources.known_hosts = self.old_hosts
        self.restored = value
        if (value['guard'] != self.original['guard'] or value['catalog'] != self.original['catalog']
                or value['entries'] != self.original['entries']):
            raise Failure('Protected profile data, subvolumes or boot catalog changed')
        if recovery:
            raise Failure('Profile scenario needed recovery to return to the original root; see cleanup evidence')
        return value


@contextmanager
def profile_scenario(resources: DeviceResources, kind: Profile, *, lab: Lab, media_smoke=False) -> Iterator[ProfileScenario]:
    scenario = (ProfileScenario(resources, kind, lab=lab, media_smoke=True) if media_smoke
                else ProfileScenario(resources, kind, lab=lab))
    scenario.begin()
    try:
        yield scenario
    finally:
        deadline = resources.deadline
        try:
            resources.deadline = max(deadline, time.time() + 180)
            try:
                with cleanup_access(resources):
                    scenario.restore()
            except BaseException as error:
                if scenario.mutated:
                    resources.quarantined = 'Profile restoration did not complete: ' + str(error)
                raise
        finally:
            resources.deadline = deadline
            resources.known_hosts = scenario.old_hosts
