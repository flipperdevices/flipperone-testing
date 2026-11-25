"""Shipped user updater, real profile boots and persistence observations."""
from contextlib import contextmanager
import re
import signal
import socket
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, NotLaunched, require_available
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step
from .lifecycle import HANDOVER_START, ProfileScenario


class UserUpdateScenario(ProfileScenario):
    def __init__(self, context, source_build, target_build):
        super().__init__(context, 'Desktop')
        if any(not isinstance(build, str) or not re.fullmatch('[1-9][0-9]*', build)
               for build in (source_build, target_build)):
            raise ValueError('Select numeric release source and newer target rootfs builds')
        if int(source_build) >= int(target_build):
            raise ValueError('Release source build must be older than the target build')
        self.request.update(source_build=source_build, target_build=target_build,
                            username=context.network['username'])
        self.pending = {}
        # Every writer unit of the case: cleanup removes their request files.
        self.units = []
        self.old_strict = getattr(context, 'ssh_strict_host_keys', False)
        self.last_network = dict(context.network)
        self.console_network = False
        self.local = bool(getattr(context.args, 'dut_host', None))
        self.request.update(managed=not self.local, ssh_address=context.network.get('address'))
        if self.local and getattr(context.shell, 'plink', None):
            raise Failure('Live user updates require OpenSSH per-profile host keys; Windows password/PuTTY is unsupported')

    def _probe(self, action):
        if action not in ('preflight', 'runtime', 'observe', 'cleanup_plan'):
            require_available(self.context)
            if self.pending:
                raise Failure('Drain the pending user-update operation before starting another writer')
        label = 'user-update-' + action
        timeout = 1650 if action in ('create', 'update', 'reject') else 90
        if action == 'cleanup':
            plan = self._probe('cleanup_plan')
            self.request['cleanup_plan'] = plan
            timeout = plan['budget'] + 40
            self.context.deadline = max(self.context.deadline, time.time() + timeout + 90)
        # /var/tmp belongs to each profile root: the runner delivers the files again
        # after a handover, including to the original root when returning for cleanup.
        scenarios = self.context.dut.scenarios
        title = 'User update ' + action
        if action not in ('create', 'seed', 'update', 'reject', 'prepare_boot', 'restore_home', 'cleanup'):
            reply = scenarios.run('user_update', action, self.request, label=label, timeout=timeout,
                                  private_mount=True, envelope=True, attach=title, failure=title + ': {error}')
        else:
            unit = 'fone-user-update-' + self.request['token'] + '-' + uuid.uuid4().hex + '.service'
            # Commands.run clamps its timeout to the overall deadline. Do not
            # start an independently budgeted remote writer if that would shorten
            # the 1600 s agent budget plus process shutdown and mount release.
            if action in ('create', 'update', 'reject') and self.context.remaining(timeout + 30) < timeout + 30:
                raise Failure('Not enough time for the full user-update probe and shutdown allowance')
            # A request the runner would refuse fails here, before anything is recorded:
            # recorded ownership of a create that never ran sends the case into a restore
            # that cannot find this scenario's root.
            scenarios.refuse_request_file(self.request, label)
            # Record ownership BEFORE an SSH command can enqueue the service.
            if action == 'create':
                self.mutated = True
            self.pending[unit] = self.last['boot_id']
            self.units.append(unit)
            budget = 1620 if action in ('create', 'update', 'reject') else timeout - 10
            try:
                # A failed reply raises here too, so the writer is drained below before it propagates.
                reply = scenarios.run('user_update', action, self.request, label=label, timeout=timeout,
                                      unit=unit, runtime=budget, private_mount=True, envelope=True, attach=title,
                                      failure=title + ': {error}')
            except (ConnectionLost, CommandTimeout):
                # No usable SSH: the unit stays pending for the case drain, over the
                # CPU console when managed.
                raise
            except BaseException as error:
                # A reply that is not JSON may come from an enqueued writer; after a
                # NotLaunched the drain only confirms that, and fences a late start.
                try:
                    self._stop_pending()
                except Exception as drain_error:
                    raise error from drain_error
                if action == 'create' and isinstance(error, NotLaunched):
                    # The guard refused before it started anything: no clone and no
                    # sentinel, so a restore could only fail and quarantine. The unit
                    # stays in units, so its request file is still removed.
                    self.mutated = False
                raise
            self._stop_pending()
        return reply['value']

    def _stop_pending(self):
        for unit, boot_id in list(self.pending.items()):
            response = self.context.shell.run([
                'sudo', '-n', 'python3', '-B', '-c', (AGENTS_ROOT / 'user_update_control.py').read_text(), unit, boot_id],
                'user-update-drain-writer', timeout=75 if unit.startswith('fone-user-boot-') else 55, check=False,
                script='user_update_control.py')
            result = json_reply(response.stdout, 'user-update-drain-writer')
            self.attach('User update writer completion', result)
            if response.returncode or result.get('status') != 'passed' or not result.get('value', {}).get('stopped'):
                raise Failure('Cannot confirm the user-update writer has stopped: ' + str(result))
            del self.pending[unit]

    @step('Record the selected release stock and original bootable root before updates')
    def begin(self):
        if self.context.remaining(1900) < 1900:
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
            held = self.context.shell.run(['sleep', str(HANDOVER_START)], 'await-profile-handover',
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
            self.context.network = self.context.dut.lab.discover_network(
                self.last_network, self.original['network_link'])
            self.last_network = dict(self.context.network)
            self.console_network = True
            return
        # Direct access uses an explicit stable network address. The full root,
        # UUID and new SSH invocation are still checked by ProfileScenario.boot.
        network = self.context.network
        deadline = min(self.context.deadline, time.time() + 120)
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
            self.context.shell.run([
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
        path = self.context.output / ('.known_hosts-profile-' + identity)
        # The key authenticates the profile across DHCP changes; only keys read
        # through the prior trusted root are admitted to these private files.
        path.write_text(''.join('* ' + key + '\n' for key in keys))
        path.chmod(0o600)
        self.hosts[identity] = path

    def _select_hosts(self, subvolume):
        path = self.hosts.get(subvolume['UUID'])
        if path is None or not path.is_file() or not path.read_text().strip():
            raise Failure('Boot target SSH host keys were not pinned before handover')
        self.context.known_hosts = path
        self.context.ssh_strict_host_keys = True

    @step('Boot profile {name} and wait for its default systemd target')
    def boot(self, name, subvolume, *, cold=False):
        self._pin_boot_keys(name, subvolume)
        observed = super().boot(name, subvolume, cold=cold)
        self._drain_pending()
        deadline = min(self.context.deadline, time.time() + 60)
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
        original_deadline = self.context.deadline
        try:
            if expected_wifi is not None:
                self.context.deadline = min(original_deadline, time.time() + 60)
            observed = self._probe('observe')
            while (expected_wifi is not None and observed['active_wifi'] != expected_wifi
                   and time.time() < self.context.deadline):
                time.sleep(min(2, self.context.deadline - time.time()))
                if time.time() < self.context.deadline:
                    observed = self._probe('observe')
            return observed
        finally:
            self.context.deadline = original_deadline


    def _trusted_recovery(self, work):
        # Only keys established earlier in this scenario are trusted here.
        trusted = self.context.output / ('.known_hosts-recovery-' + self.request['token'])
        keys = {p.read_text() for p in {self.old_hosts, *self.hosts.values()}
                if p.is_file() and p.read_text().strip()}
        if not keys:
            raise Failure('No established scenario SSH host keys for recovery')
        trusted.write_text('\n'.join(sorted(keys)) + '\n')
        trusted.chmod(0o600)
        self.context.known_hosts = trusted
        old_strict = getattr(self.context, 'ssh_strict_host_keys', False)
        self.context.ssh_strict_host_keys = True
        original_deadline = self.context.deadline
        deadline = min(original_deadline, time.time() + 120)
        self.context.deadline = deadline
        error = None
        try:
            while time.time() < deadline:
                try:
                    if not self.local:
                        network = self.context.dut.lab.refresh_network()
                        if self.console_network:
                            # The lease may still contain its pre-handover IP.
                            # Address discovery came directly from the leased DUT.
                            self.context.network = dict(self.last_network)
                        elif network is None:
                            # The lease still grants this DUT, but a failed
                            # transition can omit its network. This is only a
                            # candidate address; pinned keys and root UUIDs
                            # authenticate the returning runtime separately.
                            self.context.network = dict(self.last_network)
                        else:
                            self.last_network = dict(network)
                    return work()
                except (ConnectionLost, CommandTimeout) as failure:
                    error = failure
                    time.sleep(min(2, max(0, deadline - time.time())))
                    continue
            raise Failure('Scenario SSH recovery did not finish within 120 seconds') from error
        finally:
            self.context.ssh_strict_host_keys = old_strict
            self.context.deadline = original_deadline

    def _drain_pending(self):
        if not self.pending:
            return
        if self.local:
            return self._trusted_recovery(self._stop_pending)
        # DHCP may already have changed while the lease still has the old IP.
        # Prove shutdown through the leased UART before fo state may rediscover/reset.
        owned = list(self.pending.items())
        source = (AGENTS_ROOT / 'user_update_control.py').read_text().split("\nif __name__ ==", 1)[0]
        source += '\nvalue = [stop(unit, boot) for unit, boot in ' + repr(owned) + ']\n'
        replies = self.context.dut.lab.console_probe(source, self.last_network, timeout=80)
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
def user_update_scenario(context, source_build, target_build):
    scenario = UserUpdateScenario(context, source_build, target_build)
    previous_handler = signal.getsignal(signal.SIGTERM)
    def terminated(signum, _frame):
        context.user_update_interrupted = True
        # A second TERM must not interrupt the already bounded finalizer.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if not getattr(context, 'user_update_cleanup_active', False):
            raise SystemExit(128 + signum)
    try:
        signal.signal(signal.SIGTERM, terminated)
    except ValueError as error:
        raise Failure('Live user updates require main-thread termination handling') from error
    try:
        scenario.begin()
        yield scenario
    finally:
        deadline = context.deadline
        previous_cleanup = getattr(context, 'user_update_cleanup_active', False)
        context.user_update_cleanup_active = True
        cleanup_failed = True
        try:
            context.deadline = (time.time() + 480 if getattr(context, 'user_update_interrupted', False)
                                else max(deadline, time.time() + 480))
            try:
                scenario.restore()
            except BaseException as error:
                if getattr(scenario, 'mutated', False):
                    context.quarantined = 'User-update restoration did not complete: ' + str(error)
                    context.user_update_recovery = scenario
                raise
            finally:
                if getattr(scenario, 'pending', {}):
                    context.deadline = max(context.deadline, time.time() + 180)
                    try:
                        scenario._drain_pending()
                    except BaseException as error:
                        context.quarantined = 'User-update writer shutdown was not confirmed: ' + str(error)
                        context.user_update_recovery = scenario
                        raise
                if not getattr(scenario, 'pending', {}):
                    if getattr(scenario, 'restored', None) is not None:
                        scenario._select_hosts(scenario.original['subvolume'])
                    context.dut.scenarios.remove('user_update', label='user-update-remove-probes',
                                                 requests=scenario.units)
            cleanup_failed = False
        finally:
            context.known_hosts = scenario.old_hosts
            context.ssh_strict_host_keys = getattr(scenario, 'old_strict', False)
            context.deadline = deadline
            context.user_update_cleanup_active = previous_cleanup
            signal.signal(signal.SIGTERM, previous_handler)
            if getattr(context, 'user_update_interrupted', False) and not cleanup_failed:
                raise SystemExit(128 + signal.SIGTERM)
