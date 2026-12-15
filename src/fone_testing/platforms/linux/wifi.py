"""Wi-Fi component; SSH framing and file transfer belong to the transport."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import PurePosixPath
from typing import Iterator
from fone_testing.runtime.resources import DeviceResources
import shlex
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.infrastructure.equipment.mikrotik.wifi import CHUNK_BYTES, CHUNKS, chunk
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import ConnectionLost, Failure, require_available, cleanup_access
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT
from fone_testing.runtime.steps import step

# The http-server mode of platforms/linux/remote/network_link.py.
PAYLOAD_BYTES = CHUNKS * CHUNK_BYTES
# Begin to second exchange; below the 300 s DUT cleanup timer armed at begin.
SCENARIO_SECONDS = 240
# A stage that would start with less time left fails instead of starting.
MINIMUM_STAGE_SECONDS = 10
# Time an agent wait mode may need beyond its own timeout: SSH setup, ping and route checks.
SSH_MARGIN = 20


def reference_digests(nonce):
    """SHA-256 of the upload and of the download stream the link helper exchanges for ``nonce``."""
    upload, download = hashlib.sha256(), hashlib.sha256()
    for index in range(CHUNKS):
        upload.update(chunk(nonce, 'u', index).encode())
        download.update(chunk(nonce, 'd', index).encode())
    return upload.hexdigest(), download.hexdigest()


@dataclass(frozen=True)
class WifiNetwork:
    ssid: str
    security: str
    band: str
    bssid: str
    gateway: str
    subnet: str
    passphrase: str = field(default='', repr=False)
    hidden: bool = False


@dataclass(frozen=True)
class WifiConnection:
    ssid: str
    security: str
    band: str
    bssid: str
    interface: str
    address: str
    channel: int
    seconds: float
    gateway_ping_exit_code: int
    routes_before: list[dict]
    routes_after: list[dict]


class WifiClient(Component):
    def __init__(self, resources: DeviceResources):
        super().__init__(resources)
        self.uploaded = False
        self.sequence = 0
        self.id = uuid.uuid4().hex[:8]

    @step('Connect to the requested Wi-Fi network and measure connectivity')
    def connect(self, ap: WifiNetwork) -> dict:
        return self._scenario(ap)

    @step('Switch between the requested Wi-Fi networks and measure each connection')
    def switch(self, *aps: WifiNetwork) -> dict:
        return self._scenario(*aps)

    def _scenario(self, *aps):
        ctx = self.resources
        if not 1 <= len(aps) <= 8:
            raise ValueError('A Wi-Fi scenario needs 1..8 networks')
        networks = [asdict(ap) for ap in aps]
        gateway, subnet = aps[0].gateway, aps[0].subnet
        if any((ap.gateway, ap.subnet) != (gateway, subnet) for ap in aps):
            raise ValueError('A Wi-Fi scenario requires a common gateway and subnet')
        self.attach('Requested Wi-Fi connections', [
            {key: value for key, value in network.items() if key != 'passphrase'} for network in networks
        ])
        if not self.uploaded:
            script = (LINUX_REMOTE_ROOT / 'wifi.py').read_bytes()
            with self.step('Upload the bounded Wi-Fi scenario runner'):
                ctx.shell.upload(ctx.remote + '/wifi_client.py', script, 'wifi-upload')
            self.uploaded = True
        self.sequence += 1
        label = f'wifi-{self.id}-{self.sequence}'
        request = {'gateway': gateway, 'subnet': subnet, 'aps': networks}
        with self.step('Join each requested network on the DUT, ping its gateway and restore the Wi-Fi settings'):
            response = ctx.shell.run(['sudo', '-n', 'python3', ctx.remote + '/wifi_client.py'],
                label, input=json.dumps(request).encode(), timeout=240, check=False)
            # Without a reply the cleanup watchdogs on the DUT remain armed.
            result = json_reply(response.stdout, label)
            write_json(ctx.output / (label + '.json'), result)
            self.attach('Wi-Fi connections and restoration', result)
        if response.returncode == 0 and result.get('status') == 'passed':
            with self.step('Verify reported restoration of the DUT Wi-Fi settings'):
                restoration = result.get('restoration')
                if (not isinstance(restoration, dict)
                        or restoration.get('temporary_profiles_removed') != len(aps)
                        or restoration.get('radio') not in ('enabled', 'disabled')
                        or restoration.get('autoconnect') not in ('yes', 'no')):
                    raise Failure('DUT did not confirm complete Wi-Fi restoration')
                self.attach('Restored DUT Wi-Fi state', restoration)
        return {**result, 'exit_code': response.returncode}

    @contextmanager
    def hold(self, ap: WifiNetwork, label: str = 'wifi', *, payload: bool = False) -> Iterator['WifiSession']:
        """Hold one autoconnect profile and release it even after a failed operation."""
        ctx = self.resources
        self.attach('Requested Wi-Fi connection', {key: value for key, value in asdict(ap).items()
                                                       if key != 'passphrase'})
        self.sequence += 1
        run = {'label': f'{label}-{self.id}-{self.sequence}', 'agent': ctx.remote + '/wifi_client.py',
               # The session token names root-owned DUT paths; it is no credential.
               'session': uuid.uuid4().hex, 'begun': False, 'held': False, 'active': False, 'files': []}
        try:
            if not self.uploaded:
                script = (LINUX_REMOTE_ROOT / 'wifi.py').read_bytes()
                with self.step('Upload the bounded Wi-Fi scenario runner'):
                    ctx.shell.upload(run['agent'], script, 'wifi-upload')
                self.uploaded = True
            if payload:
                run['helper'] = ctx.remote + f'/wifi-link-{self.id}-{self.sequence}.py'
                run['files'].append(run['helper'])
                with self.step('Upload the interface-bound payload helper'):
                    ctx.shell.upload(run['helper'], (LINUX_REMOTE_ROOT / 'network_link.py').read_bytes(),
                                     run['label'] + '-upload')
            deadline = time.monotonic() + SCENARIO_SECONDS
            request = {'gateway': ap.gateway, 'subnet': ap.subnet,
                       'aps': [asdict(ap)], 'hold': True, 'session': run['session']}
            with self.step('Join the network on the DUT and hold the connection'):
                timeout = self._budget(deadline, 'begin', 150)
                run['begun'] = True
                result = self._agent(run['agent'], None, request, run['label'] + '-begin', timeout)
                if result.get('status') != 'held' or result.get('session') != run['session']:
                    raise Failure('Wi-Fi scenario failed: ' + str(result.get('error', 'DUT helper failed')))
                run['held'] = True
            run['active'] = True
            try:
                yield WifiSession(self, run, ap.gateway, WifiConnection(**result['connections'][0]), deadline)
            finally:
                run['active'] = False
        except BaseException as error:
            problems, lost = self._restore(run)
            if problems and isinstance(error, Exception):
                # Preserve the scenario verdict and the exception type used by DUT recovery.
                kind = ConnectionLost if lost or isinstance(error, ConnectionLost) else Failure
                raise kind(str(error) + '; ' + '; '.join(problems)) from error
            raise
        else:
            problems, lost = self._restore(run)
            if problems:
                raise (ConnectionLost if lost else Failure)('; '.join(problems))

    @staticmethod
    def _budget(deadline, stage, cap):
        """Seconds a stage may take: its own cap or what is left of the scenario budget."""
        left = deadline - time.monotonic()
        if left < MINIMUM_STAGE_SECONDS:
            raise Failure(f'Wi-Fi scenario budget of {SCENARIO_SECONDS} s exhausted before {stage}')
        return int(min(cap, left))

    def _agent(self, agent, mode, request, label, timeout, *, purpose='operation'):
        """One call of the uploaded Wi-Fi agent; only the begin request carries a credential."""
        ctx = self.resources
        argv = ['sudo', '-n', 'python3', agent] + ([mode] if mode else [])
        response = ctx.shell.run(argv, label, input=json.dumps(request).encode(), timeout=timeout, check=False, purpose=purpose)
        result = json_reply(response.stdout, label)
        write_json(ctx.output / (label + '.json'), result)
        self.attach('Wi-Fi agent reply: ' + (mode or 'begin').removeprefix('--'), result)
        if response.returncode and result.get('status') in ('passed', 'held'):
            return {'status': 'failed', 'error': 'DUT helper exited ' + str(response.returncode)}
        return result

    def _restore(self, run):
        """Release the held DUT session and remove this run's files.

        Returns the problems found and whether any of them was a lost DUT transport.
        Runs once the begin call was attempted, outside the scenario budget.
        """
        with cleanup_access(self.resources):
            ctx = self.resources
            problems, lost = [], False
            if run['begun']:
                try:
                    with self.step('Release the held Wi-Fi session and verify the DUT Wi-Fi settings are restored'):
                        result = self._agent(run['agent'], '--release', {'session': run['session']},
                                             run['label'] + '-release', 120, purpose='cleanup')
                        if result.get('status') != 'passed':
                            raise Failure(str(result.get('error', 'release failed')))
                        # A begin that never held a session restored the DUT itself.
                        if not (result.get('session') == 'absent' and not run['held']):
                            restoration = result.get('restoration')
                            if (result.get('session') != 'released' or not isinstance(restoration, dict)
                                    or restoration.get('temporary_profiles_removed') != 1
                                    or restoration.get('radio') not in ('enabled', 'disabled')
                                    or restoration.get('autoconnect') not in ('yes', 'no')):
                                raise Failure('the held session was not released')
                            self.attach('Restored DUT Wi-Fi state', restoration)
                except Failure as error:
                    lost = lost or isinstance(error, ConnectionLost)
                    problems.append('DUT did not confirm complete Wi-Fi restoration: ' + str(error))
            if run['files']:
                try:
                    with self.step('Remove the payload helper and its results from the DUT'):
                        ctx.shell.run(['rm', '-f', *run['files']], run['label'] + '-cleanup', timeout=10, purpose='cleanup')
                except Failure as error:
                    lost = lost or isinstance(error, ConnectionLost)
                    problems.append('DUT payload helper files were not removed: ' + str(error))
            return problems, lost


class WifiSession(Component):
    """Operations on one held connection; its client owns the lifetime and cleanup."""
    def __init__(self, client: WifiClient, run: dict, gateway: str, initial: WifiConnection, deadline: float):
        super().__init__(client.resources)
        self._client, self._run = client, run
        self._gateway, self._deadline = gateway, deadline
        self.initial = initial

    def _active(self):
        require_available(self.resources)
        if not self._run['active']:
            raise Failure('This Wi-Fi session is closed')
        return self._run

    def wait_down(self):
        run, deadline = self._active(), self._deadline
        with self.step('Wait until the DUT reports the Wi-Fi link down'):
            seconds = self._client._budget(deadline, 'wait-down', 30)
            down = self._client._agent(run['agent'], '--wait-down', {'session': run['session'], 'timeout': seconds},
                               run['label'] + '-wait-down', seconds + SSH_MARGIN)
            return down

    def wait_up(self):
        run, deadline = self._active(), self._deadline
        with self.step('Wait until the DUT rejoins the same network by itself'):
            seconds = self._client._budget(deadline, 'wait-up', 90)
            up = self._client._agent(run['agent'], '--wait-up', {'session': run['session'], 'timeout': seconds},
                             run['label'] + '-wait-up', seconds + SSH_MARGIN)
            return up

    def exchange(self, router, *, connection=None, stage='exchange'):
        """One fresh-nonce exchange: the DUT listens on its Wi-Fi address, the router fetches."""
        run = self._active()
        if 'helper' not in run:
            raise Failure('Open a Wi-Fi session with payload=True before exchanging data')
        connection = connection or self.initial
        gateway, deadline = self._gateway, self._deadline
        ctx = self.resources
        nonce = uuid.uuid4().hex
        label = run['label'] + '-' + stage.replace(' ', '-')
        result_path = ctx.remote + '/wifi-link-' + nonce + '.jsonl'
        request = {'interface': connection.interface, 'address': connection.address,
                   'remote_address': gateway, 'nonce': nonce}
        command = shlex.join(['sudo', '-n', 'python3', run['helper'], 'http-server', json.dumps(request)])
        command += ' > ' + shlex.quote(result_path)
        with self.step('Exchange 256 KiB of reference data in each direction with the access point router'):
            readiness = self._client._budget(deadline, stage, 8)
            run['files'].append(result_path)
            with ExitStack() as stack:
                with self.step('Start the interface-bound listener on the DUT and wait until it accepts connections'):
                    process = stack.enter_context(ctx.shell.background(
                        ['sh', '-c', command], label + '-server', timeout=35,
                        shown=[PurePosixPath(run['helper']).name, 'http-server', json.dumps(request)],
                        via=['sh -c', 'sudo', 'python3', 'output > ' + PurePosixPath(result_path).name]))
                    ready = time.monotonic() + readiness
                    while True:
                        output = ctx.shell.run(['cat', result_path], label + '-listener', check=False).stdout
                        try:
                            status = json_reply(output, label + '-listener')
                        except Failure:
                            status = {}
                        if status.get('status') == 'listening':
                            break
                        if process.poll() is not None or time.monotonic() >= ready:
                            raise Failure('DUT Wi-Fi payload listener did not become ready')
                        time.sleep(0.2)
                client = router.ap_exchange(address=connection.address, gateway=gateway, port=status['port'], nonce=nonce)
                with self.step('Read the listener result on the DUT'):
                    process.wait(timeout=8)
                    server = json_reply(ctx.shell.run(['cat', result_path], label + '-result').stdout,
                                        label + '-result')
            write_json(ctx.output / (label + '.json'), {'router': client, 'dut': server})
            transfer = {'nonce': nonce, 'address': connection.address, 'client': client, 'server': server}
            self.attach('Wi-Fi payload exchange', transfer)
            # The budget bounds the end of an exchange too: one that completes late does not pass.
            if time.monotonic() > deadline:
                raise Failure(f'Wi-Fi scenario budget of {SCENARIO_SECONDS} s exhausted during the {stage}')
        return transfer
