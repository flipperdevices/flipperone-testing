"""Real product profiles, actual handovers, and verified restoration in a lease."""
from contextlib import contextmanager
import json
import re
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step

# Measured on the bench: boot-profile announces the reboot 3-15 s after the request (a
# pivot is quick, a kexec loads its image first) and the next profile is up 11-17 s later.
# fo-lab resets a CPU whose console stays silent for 5 s, and that cold boot starts the
# default profile instead of the requested one. So fo-lab is asked only after the handover.
HANDOVER_START = 60   # the running profile stops answering within this
HANDOVER_FINISH = 45  # the next profile answers within this when it keeps the address
HANDOVER_POLL = 0.5


class ProfileScenario(Component):
    def __init__(self, context, kind):
        super().__init__(context)
        if kind not in ('Desktop', 'Minimal', 'Router'):
            raise ValueError('Unknown shipped product profile')
        self.request = {'token': uuid.uuid4().hex, 'kind': kind}
        self.original = None
        self.target = None
        self.old_hosts = context.known_hosts
        self.hosts = {}
        self.last = None
        self.mutated = False
        self.restored = None

    def _probe(self, action):
        source = (AGENTS_ROOT / 'profiles.py').read_text()
        label = 'profile-' + self.request['kind'].lower() + '-' + action
        response = self.context.shell.run(
            ['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
             'python3', '-c', source, 'live', action],
            label, timeout=90, input=json.dumps(self.request).encode(), check=False)
        value = json_reply(response.stdout, label)
        self.attach('Product profile ' + action, value)
        if response.returncode or value.get('status') != 'passed':
            raise Failure('Product profile ' + action + ': ' + str(value.get('error', response.returncode)))
        return value['value']

    def _wait(self, condition, seconds):
        """Poll until the condition holds; False when it did not within the time given."""
        end = time.monotonic() + self.context.remaining(seconds)
        while not condition():
            if time.monotonic() >= end:
                return False
            time.sleep(HANDOVER_POLL)
        return True

    def _await_handover(self):
        """Return once the running profile is gone and the next one has had its time to start.

        Only the address of the profile that is running now is relied on. The next
        profile may come up elsewhere, so its answer there merely ends the wait early.
        """
        shell = self.context.shell
        with self.step(f'Wait up to {HANDOVER_START} s for the running profile to stop accepting SSH connections'):
            if not self._wait(lambda: not shell.accepts_connections(), HANDOVER_START):
                raise Failure(f'The running profile still accepted SSH connections {HANDOVER_START} seconds '
                              'after the boot request')
        with self.step(f'Wait up to {HANDOVER_FINISH} s for the next profile to accept SSH connections'):
            answered = self._wait(shell.accepts_connections, HANDOVER_FINISH)
            self.attach('Profile handover', {'next_profile_answers_at_the_previous_address': answered})

    @step('Record the original root, shipped golden base, configuration and boot catalog')
    def begin(self):
        self.original = self._probe('preflight')
        self.request['original'] = self.original
        self.last = self.original['runtime']
        self.hosts[self.original['subvolume']['UUID']] = self.old_hosts
        return self.original

    @step('Create a new bootable product profile from its installed Flipper golden base')
    def create(self):
        # A failed command can still leave a partial clone/sentinel. Always finalize.
        self.mutated = True
        self.target = self._probe('create')
        self.request['target_uuid'] = self.target['subvolume']['UUID']
        return self.target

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

    @step('Boot product profile {name} and rediscover the leased DUT through its CPU console')
    def boot(self, name, subvolume):
        if not re.fullmatch(r'@[A-Za-z0-9_-]+', name):
            raise ValueError('Invalid profile boot target')
        if name not in (self.original['name'], self.original['name_new']):
            raise ValueError('Boot target is outside this profile scenario')
        prior = self.last or self._probe('runtime')
        unit = 'fone-profile-' + uuid.uuid4().hex[:16]
        with self.step('Request the profile boot'):
            # A transient timer is allowed to fire up to a minute late unless told otherwise.
            self.context.shell.run(['sudo', '-n', 'systemd-run', '--unit=' + unit, '--on-active=2s',
                                    '--timer-property=AccuracySec=100ms', 'boot-profile', name],
                                   'request-profile-boot', timeout=15)
        self._await_handover()
        # This state-only call uses MCU/probe/CPU UART independently of the old
        # SSH address. It neither installs a profile nor restores a baseline.
        self.context.dut.lab.switch_runtime('linux')
        self.context.known_hosts = self.hosts.setdefault(subvolume['UUID'],
            self.context.output / ('.known_hosts-profile-' + subvolume['UUID']))
        with self.step('Read the running root, kernel and services over SSH'):
            observed = self._probe('runtime')
            self.last = observed
        with self.step('Verify the requested subvolume is mounted after a new boot'):
            if observed['fsroot'] != '/' + name or observed['profile']['subvolume'] != subvolume:
                raise Failure('Profile handover did not mount the requested subvolume identity')
            if observed['boot_id'] == prior['boot_id'] and observed['ssh_invocation'] == prior['ssh_invocation']:
                raise Failure('Profile handover did not produce a new kernel boot or SSH service invocation')
        return observed

    @step('Return to the exact original root and verify protected profiles, boot catalog and cleanup')
    def restore(self):
        if not self.mutated:
            return None
        recovery = False
        try:
            active = self._probe('runtime')
        except Exception:
            recovery = True
            self.context.dut.lab.switch_runtime('linux')
            # A recovery may have cold-booted the original root; keep that host's
            # trust file separate from all clones, including at a reused DHCP IP.
            report = json.loads((self.context.output / 'runtime-linux.json').read_text())
            name = report.get('report', {}).get('versions', {}).get('linux', {}).get('profile')
            if '@' + str(name) == self.original['name']:
                self.context.known_hosts = self.old_hosts
            elif '@' + str(name) == self.original['name_new'] and self.target is not None:
                self.context.known_hosts = self.hosts.setdefault(self.target['subvolume']['UUID'],
                    self.context.output / ('.known_hosts-profile-' + self.target['subvolume']['UUID']))
            else:
                raise Failure('Console recovery returned a profile outside this scenario')
            active = self._probe('runtime')
        if active['profile']['subvolume'] != self.original['subvolume'] or active['fsroot'] != '/' + self.original['name']:
            active = self.boot(self.original['name'], self.original['subvolume'])
        sentinel = 'original-' + self.request['token'] + '\n'
        if active['origin_sentinel'] != sentinel:
            raise Failure('Original profile sentinel did not survive the profile scenario')
        value = self._probe('cleanup')
        self.context.known_hosts = self.old_hosts
        self.restored = value
        if (value['guard'] != self.original['guard'] or value['catalog'] != self.original['catalog']
                or value['entries'] != self.original['entries']):
            raise Failure('Protected profile data, subvolumes or boot catalog changed')
        if recovery:
            raise Failure('Profile scenario needed recovery to return to the original root; see cleanup evidence')
        return value


@contextmanager
def profile_scenario(context, kind):
    scenario = ProfileScenario(context, kind)
    scenario.begin()
    try:
        yield scenario
    finally:
        deadline = context.deadline
        try:
            context.deadline = max(deadline, time.time() + 180)
            scenario.restore()
        finally:
            context.deadline = deadline
            context.known_hosts = scenario.old_hosts
