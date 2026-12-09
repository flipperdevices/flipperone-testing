"""Shipped user updater, real profile boots and persistence observations."""
from contextlib import contextmanager
from collections.abc import Iterator
import json
from pathlib import Path
import re
import signal
import socket
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, require_available
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step
from tests.linux.profiles.session import HANDOVER_START, LIVE_AGENT, ProfileScenario
from fone_testing.runtime.resources import DeviceResources
from fone_testing.infrastructure.lab.client import Lab


class UserUpdateScenario(ProfileScenario):
    def __init__(self, resources: DeviceResources, source_build: str, target_build: str, *, lab: Lab, local: bool = False):
        super().__init__(resources, 'Desktop', lab=lab)
        if any(not isinstance(build, str) or not re.fullmatch('[1-9][0-9]*', build)
               for build in (source_build, target_build)):
            raise ValueError('Select numeric release source and newer target rootfs builds')
        if int(source_build) >= int(target_build):
            raise ValueError('Release source build must be older than the target build')
        self.request.update(source_build=source_build, target_build=target_build,
                            username=resources.network['username'])
        self.remote = resources.remote + '/user-update-' + self.request['token']
        self.pending = {}
        self.old_strict = getattr(resources, 'ssh_strict_host_keys', False)
        self.last_network = dict(resources.network)
        self.console_network = False
        self.local = local
        self.request.update(managed=not self.local, ssh_address=resources.network.get('address'))
        if self.local and getattr(resources.shell, 'plink', None):
            raise Failure('Live user updates require OpenSSH per-profile host keys; Windows password/PuTTY is unsupported')

    def _probe(self, action):
        if action not in ('preflight', 'runtime', 'observe', 'cleanup_plan'):
            require_available(self.resources)
            if self.pending:
                raise Failure('Drain the pending user-update operation before starting another writer')
        label = 'user-update-' + action
        timeout = 1650 if action in ('create', 'update', 'reject') else 90
        if action == 'cleanup':
            plan = self._probe('cleanup_plan')
            self.request['cleanup_plan'] = plan
            timeout = plan['budget'] + 40
            self.resources.deadline = max(self.resources.deadline, time.time() + timeout + 90)
        # /var/tmp belongs to each profile root. Upload again after a handover,
        # including the original root when returning for cleanup.
        with self.step('Install the probe in the currently running profile'):
            sources = {'user_update.py': Path(__file__).with_name('agent.py'), 'live_agent.py': LIVE_AGENT}
            for name, source in sources.items():
                self.resources.shell.upload(self.remote + '/' + name, source.read_bytes(),
                                          'user-update-upload-' + name.removesuffix('.py'))
        self.resources.shell.upload(self.remote + '/profiles.py', (LINUX_REMOTE_ROOT / 'profiles.py').read_bytes(),
                                    'user-update-upload-profile-io')
        command = ['unshare', '--mount', '--propagation', 'private',
                   'python3', '-B', self.remote + '/user_update.py', action]
        payload = json.dumps(self.request).encode()
        unit = None
        if action in ('create', 'seed', 'update', 'reject', 'prepare_boot', 'restore_home', 'cleanup'):
            unit = 'fone-user-update-' + self.request['token'] + '-' + uuid.uuid4().hex + '.service'
            request_file = self.remote + '/' + unit + '.json'
            self.resources.shell.upload(request_file, payload, label + '-request')
            # Commands.run clamps its timeout to the overall deadline. Do not
            # start an independently budgeted remote writer if that would shorten
            # the 1600 s agent budget plus process shutdown and mount release.
            if action in ('create', 'update', 'reject') and self.resources.remaining(timeout + 30) < timeout + 30:
                raise Failure('Not enough time for the full user-update probe and shutdown allowance')
            # Record ownership BEFORE an SSH command can enqueue the service.
            if action == 'create':
                self.mutated = True
            self.pending[unit] = self.last['boot_id']
            budget = 1620 if action in ('create', 'update', 'reject') else timeout - 10
            command = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=' + unit,
                       '--property=Type=exec', '--property=Slice=system.slice',
                       '--property=KillMode=control-group', '--property=SendSIGKILL=yes',
                       '--property=TimeoutStopSec=10s', '--property=RuntimeMaxSec=' + str(budget),
                       '--property=ExecCondition=/usr/bin/test ! -e /run/' + unit + '.cancelled',
                       *command, request_file]
            payload = None
        response = self.resources.shell.run(['sudo', '-n', *command], label,
            timeout=timeout, input=payload, check=False)
        if unit is not None:
            self._stop_pending()
        result = json_reply(response.stdout, label)
        self.attach('User update ' + action, result)
        if response.returncode or result.get('status') != 'passed':
            raise Failure('User update ' + action + ': ' + str(result.get('error', response.returncode)))
        return result['value']

    def _stop_pending(self):
        for unit, boot_id in list(self.pending.items()):
            response = self.resources.shell.run([
                'sudo', '-n', 'python3', '-B', '-c', (LINUX_REMOTE_ROOT / 'user_update_control.py').read_text(), unit, boot_id],
                'user-update-drain-writer', timeout=75 if unit.startswith('fone-user-boot-') else 55, check=False,
                script='user_update_control.py')
            result = json_reply(response.stdout, 'user-update-drain-writer')
            self.attach('User update writer completion', result)
            if response.returncode or result.get('status') != 'passed' or not result.get('value', {}).get('stopped'):
                raise Failure('Cannot confirm the user-update writer has stopped: ' + str(result))
            del self.pending[unit]

    @step('Record the selected release stock and original bootable root before updates')
    def begin(self):
        if self.resources.remaining(1900) < 1900:
            raise Failure('A live user update case needs at least 1900 seconds remaining')
        value = super().begin()
        self._store_host_keys(value['subvolume']['UUID'], value['host_keys'])
        self._select_hosts(value['subvolume'])
        return value

    @step('Prepare and create a pristine profile from the selected release stock')
    def create(self):
        self.target = self._probe('create')
        self.request['target_uuid'] = self.target['subvolume']['UUID']
        stock = self.target['source_stock']
        self.original.update(stock_subvolume=stock['subvolume'], stock_release={'BUILD_ID': stock['build']},
                             stock_kernels=stock['kernels'], stock_default_target=stock['default_target'])
        return self.target

    def _await_handover(self):
        if not self.local:
            return super()._await_handover()
        try:
            held = self.resources.shell.run(['sleep', str(HANDOVER_START)], 'await-profile-handover',
                                          timeout=HANDOVER_START + 20, check=False)
        except ConnectionLost:
            return
        if held.returncode == 0:
            raise Failure('Profile boot did not terminate the original SSH session')

    def _rediscover(self):
        # Cancel/drain through UART before non-reset address discovery. The
        # leased console also works when DHCP invalidated the old SSH address.
        self._drain_pending()
        if not self.local:
            self.resources.network = self.lab.discover_network(
                self.last_network, self.original['network_link'])
            self.last_network = dict(self.resources.network)
            self.console_network = True
            return
        # Direct access uses an explicit stable network address. The full root,
        # UUID and new SSH invocation are still checked by ProfileScenario.boot.
        network = self.resources.network
        deadline = min(self.resources.deadline, time.time() + 120)
        while time.time() < deadline:
            try:
                with socket.create_connection((network['address'], network.get('port', 22)), timeout=3):
                    return
            except OSError:
                time.sleep(2)
        raise Failure('Direct DUT address did not return after the profile boot')

    def _schedule_boot(self, name, *, cold):
        unit = 'fone-user-boot-' + self.request['token'] + '-' + uuid.uuid4().hex + '.service'
        self.pending[unit] = self.last['boot_id']
        with self.step('Request the tracked profile boot'):
            self.resources.shell.run([
                'sudo', '-n', 'systemd-run', '--unit=' + unit.removesuffix('.service'),
                '--collect', '--on-active=2s', '--timer-property=AccuracySec=100ms',
                '--property=KillMode=control-group', '--property=TimeoutStopSec=10s',
                '--property=RuntimeMaxSec=90s',
                '--property=ExecCondition=/usr/bin/test ! -e /run/' + unit + '.cancelled',
                'boot-profile', *(['--no-pivot'] if cold else []), name],
                'request-profile-boot', timeout=15)

    def _pin_boot_keys(self, name, subvolume):
        self.request.update(boot_profile=name, boot_uuid=subvolume['UUID'])
        value = self._probe('prepare_boot')
        if value['subvolume_uuid'] != subvolume['UUID'] or not value['host_keys']:
            raise Failure('No authenticated SSH host key for the requested boot')
        self._store_host_keys(subvolume['UUID'], value['host_keys'])

    def _store_host_keys(self, identity, keys):
        path = self.resources.output / ('.known_hosts-profile-' + identity)
        # The key authenticates the profile across DHCP changes; only keys read
        # through the prior trusted root are admitted to these private files.
        path.write_text(''.join('* ' + key + '\n' for key in keys))
        path.chmod(0o600)
        self.hosts[identity] = path

    def _select_hosts(self, subvolume):
        path = self.hosts.get(subvolume['UUID'])
        if path is None or not path.is_file() or not path.read_text().strip():
            raise Failure('Boot target SSH host keys were not pinned before handover')
        self.resources.known_hosts = path
        self.resources.ssh_strict_host_keys = True

    @step('Boot profile {name} and wait for its default systemd target')
    def boot(self, name, subvolume, *, cold=False):
        self._pin_boot_keys(name, subvolume)
        observed = super().boot(name, subvolume, cold=cold)
        self._drain_pending()
        deadline = min(self.resources.deadline, time.time() + 60)
        while observed['default_target_active'] != 'active' and time.time() < deadline:
            time.sleep(2)
            observed = self.runtime()
        return observed

    @step('Run the shipped updater to the selected target build')
    def update(self):
        value = self._probe('update')
        # Even a nonzero updater result can have changed the clone. Keep its
        # observed identity for finalization before product assertions inspect it.
        self.target = value['target']
        self.request['target_uuid'] = self.target['subvolume']['UUID']
        return value

    @step('Submit a published package with one corrupted byte to the shipped updater')
    def reject_invalid_package(self):
        return self._probe('reject')

    @step('Read user configuration, network connections and file hashes')
    def observe(self, *, expected_wifi=None):
        original_deadline = self.resources.deadline
        try:
            if expected_wifi is not None:
                self.resources.deadline = min(original_deadline, time.time() + 60)
            observed = self._probe('observe')
            while (expected_wifi is not None and observed['active_wifi'] != expected_wifi
                   and time.time() < self.resources.deadline):
                time.sleep(min(2, self.resources.deadline - time.time()))
                if time.time() < self.resources.deadline:
                    observed = self._probe('observe')
            return observed
        finally:
            self.resources.deadline = original_deadline


    def _trusted_recovery(self, work):
        # Only keys established earlier in this scenario are trusted here.
        trusted = self.resources.output / ('.known_hosts-recovery-' + self.request['token'])
        keys = {p.read_text() for p in {self.old_hosts, *self.hosts.values()}
                if p.is_file() and p.read_text().strip()}
        if not keys:
            raise Failure('No established scenario SSH host keys for recovery')
        trusted.write_text('\n'.join(sorted(keys)) + '\n')
        trusted.chmod(0o600)
        self.resources.known_hosts = trusted
        old_strict = getattr(self.resources, 'ssh_strict_host_keys', False)
        self.resources.ssh_strict_host_keys = True
        original_deadline = self.resources.deadline
        deadline = min(original_deadline, time.time() + 120)
        self.resources.deadline = deadline
        error = None
        try:
            while time.time() < deadline:
                try:
                    if not self.local:
                        network = self.lab.refresh_network()
                        if self.console_network:
                            # The lease may still contain its pre-handover IP.
                            # Address discovery came directly from the leased DUT.
                            self.resources.network = dict(self.last_network)
                        elif network is None:
                            # The lease still grants this DUT, but a failed
                            # transition can omit its network. This is only a
                            # candidate address; pinned keys and root UUIDs
                            # authenticate the returning runtime separately.
                            self.resources.network = dict(self.last_network)
                        else:
                            self.last_network = dict(network)
                    return work()
                except (ConnectionLost, CommandTimeout) as failure:
                    error = failure
                    time.sleep(min(2, max(0, deadline - time.time())))
                    continue
            raise Failure('Scenario SSH recovery did not finish within 120 seconds') from error
        finally:
            self.resources.ssh_strict_host_keys = old_strict
            self.resources.deadline = original_deadline

    def _drain_pending(self):
        if not self.pending:
            return
        if self.local:
            return self._trusted_recovery(self._stop_pending)
        # DHCP may already have changed while the lease still has the old IP.
        # Prove shutdown through the leased UART before fo state may rediscover/reset.
        owned = list(self.pending.items())
        source = (LINUX_REMOTE_ROOT / 'user_update_control.py').read_text()
        replies = self.lab.console_probe(source, self.last_network, timeout=80, request={'owned': owned})
        if (not isinstance(replies, list) or len(replies) != len(owned)
                or {row.get('unit') for row in replies} != set(self.pending)
                or any(row.get('stopped') is not True for row in replies)):
            raise Failure('CPU console did not confirm every pending update/boot unit stopped')
        self.attach('Independent CPU-console writer/boot shutdown', replies)
        for unit, _ in owned:
            del self.pending[unit]

    def _recover_runtime(self):
        active = self._trusted_recovery(lambda: self._probe('runtime'))
        if (active['uuid'] != self.original['filesystem_uuid']
                or active['fsroot'] not in ('/' + self.original['name'], '/' + self.original['name_new'])
                or active['origin_sentinel'] != 'original-' + self.request['token'] + '\n'):
            raise Failure('Recovery found a root outside this user-update scenario')
        if (active['fsroot'] == '/' + self.original['name']
                and active['profile']['subvolume'] != self.original['subvolume']):
            raise Failure('Recovery found a replaced original profile')
        self.last = active
        return active

    @step('Return to the exact original root and remove owned update artifacts')
    def restore(self):
        if not self.mutated:
            return None
        self._drain_pending()
        readiness_error = None
        if not self.local:
            try:
                self._rediscover()
            except Failure as error:
                # Shutdown is already proved. Still attempt exact-root restoration
                # from the fresh lease/candidate address, then report readiness failure.
                readiness_error = error
        current = self._recover_runtime()
        if current['profile']['subvolume'] != self.original['subvolume']:
            current = self.boot(self.original['name'], self.original['subvolume'])
        if current['origin_sentinel'] != 'original-' + self.request['token'] + '\n':
            raise Failure('Original profile sentinel did not survive the user update case')
        self._probe('restore_home')
        value = self._probe('cleanup')
        self.restored = value
        if (value['guard'] != self.original['guard'] or value['catalog'] != self.original['catalog']
                or value['entries'] != self.original['entries']):
            raise Failure('Original profile data or boot catalog changed during the update case')
        if readiness_error is not None:
            raise Failure('Managed readiness failed during cleanup: ' + str(readiness_error))
        return value


@contextmanager
def user_update_scenario(resources: DeviceResources, source_build: str, target_build: str, *, lab: Lab, local=False) -> Iterator[UserUpdateScenario]:
    scenario = UserUpdateScenario(resources, source_build, target_build, lab=lab, local=local)
    previous_handler = signal.getsignal(signal.SIGTERM)
    def terminated(signum, _frame):
        resources.interrupted = True
        # A second TERM must not interrupt the already bounded finalizer.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if not getattr(resources, 'cleanup_active', False):
            raise SystemExit(128 + signum)
    try:
        signal.signal(signal.SIGTERM, terminated)
    except ValueError as error:
        raise Failure('Live user updates require main-thread termination handling') from error
    try:
        scenario.begin()
        yield scenario
    finally:
        deadline = resources.deadline
        previous_cleanup = getattr(resources, 'cleanup_active', False)
        resources.cleanup_active = True
        cleanup_failed = True
        try:
            resources.deadline = (time.time() + 480 if getattr(resources, 'interrupted', False)
                                else max(deadline, time.time() + 480))
            try:
                scenario.restore()
            except BaseException as error:
                if getattr(scenario, 'mutated', False):
                    resources.quarantined = 'User-update restoration did not complete: ' + str(error)
                raise
            finally:
                if getattr(scenario, 'pending', {}):
                    resources.deadline = max(resources.deadline, time.time() + 180)
                    try:
                        scenario._drain_pending()
                    except BaseException as error:
                        resources.quarantined = 'User-update writer shutdown was not confirmed: ' + str(error)
                        raise
                if not getattr(scenario, 'pending', {}):
                    if getattr(scenario, 'restored', None) is not None:
                        scenario._select_hosts(scenario.original['subvolume'])
                    with scenario.step('Remove uploaded user update probe files'):
                        resources.shell.run(['sudo', '-n', 'rm', '-rf', scenario.remote], 'user-update-remove-probes', timeout=15)
            cleanup_failed = False
        finally:
            resources.known_hosts = scenario.old_hosts
            resources.ssh_strict_host_keys = getattr(scenario, 'old_strict', False)
            resources.deadline = deadline
            resources.cleanup_active = previous_cleanup
            signal.signal(signal.SIGTERM, previous_handler)
            if getattr(resources, 'interrupted', False) and not cleanup_failed:
                raise SystemExit(128 + signal.SIGTERM)
