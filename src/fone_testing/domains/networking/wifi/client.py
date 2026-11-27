"""Wi-Fi component; SSH framing and file transfer belong to the transport."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import PurePosixPath
import shlex
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.domains.networking.wifi.router import CHUNK_BYTES, CHUNKS, chunk
from fone_testing.runtime.artifacts import write_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step

# The http-server mode of agents/linux/network_link.py.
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
    gateway_ping: str
    default_route_unchanged: bool


@dataclass(frozen=True)
class PayloadTransfer:
    nonce: str
    address: str
    upload_bytes: int
    download_bytes: int
    upload_sha256: str
    download_sha256: str
    reference_upload_sha256: str
    reference_download_sha256: str


@dataclass(frozen=True)
class LinkInterruption:
    carrier: str
    down_seconds: float
    recovery_seconds: float
    rescan_requests: int


@dataclass(frozen=True)
class InterruptedTransfer:
    before: WifiConnection
    first: PayloadTransfer
    interruption: LinkInterruption
    after: WifiConnection
    second: PayloadTransfer


class WifiClient(Component):
    def __init__(self, context):
        super().__init__(context)
        self.uploaded = False
        self.sequence = 0
        self.id = uuid.uuid4().hex[:8]

    @step('Connect to the requested Wi-Fi network and measure connectivity')
    def connect(self, ap):
        return self._scenario(ap)[0]

    @step('Switch between the requested Wi-Fi networks and measure each connection')
    def switch(self, *aps):
        return self._scenario(*aps)

    def _scenario(self, *aps):
        ctx = self.context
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
            script = (AGENTS_ROOT / 'wifi.py').read_bytes()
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
            if response.returncode or result.get('status') != 'passed':
                raise Failure('Wi-Fi scenario failed: ' + result.get('error', 'DUT helper failed'))
        with self.step('Verify reported restoration of the DUT Wi-Fi settings'):
            restoration = result.get('restoration')
            if (not isinstance(restoration, dict)
                    or restoration.get('temporary_profiles_removed') != len(aps)
                    or restoration.get('radio') not in ('enabled', 'disabled')
                    or restoration.get('autoconnect') not in ('yes', 'no')):
                raise Failure('DUT did not confirm complete Wi-Fi restoration')
            self.attach('Restored DUT Wi-Fi state', restoration)
        return tuple(WifiConnection(**row) for row in result['connections'])

    @step('Transfer reference data over Wi-Fi before and after an access point interruption')
    def transfer_across_interruption(self, ap, ap_id, router):
        """Exchange checksummed payloads across an AP outage and an automatic rejoin."""
        router.require_fetch()
        with self._held_connection(ap, 'wifi-transfer', payload=True) as (run, before, deadline):
            first = self._exchange(router, run, before, ap.gateway, 'first exchange', deadline)
            with self.step('Disable the access point'):
                router.mikrotik.disable_access_point(ap_id)
            down = self._wait_down(run, deadline, 'while the access point was disabled')
            with self.step('Enable the access point again'):
                restored = router.mikrotik.enable_access_point(ap_id)
                if restored.bssid != ap.bssid:
                    raise Failure('The access point came back with another BSSID')
            after, interruption = self._wait_up(run, deadline, down)
            second = self._exchange(router, run, after, ap.gateway, 'second exchange', deadline)
            return InterruptedTransfer(before, first, interruption, after, second)

    @step('Rejoin automatically after the original Wi-Fi SSID is restored')
    def reconnect_after_ssid_restore(self, ap, ap_id, router, *, temporary_ssid):
        with self._held_connection(ap, 'wifi-rename') as (run, before, deadline):
            with self.step('Change the SSID of the connected access point'):
                router.configure_access_point(ap_id, ssid=temporary_ssid)
            down = self._wait_down(run, deadline, 'after the SSID changed')
            with self.step('Restore the original SSID'):
                router.configure_access_point(ap_id, ssid=ap.ssid)
            after, _ = self._wait_up(run, deadline, down)
            return before, after

    @contextmanager
    def _held_connection(self, ap, label, *, payload=False):
        """Hold one autoconnect profile and release it even after a failed operation."""
        ctx = self.context
        self.attach('Requested Wi-Fi connection', {key: value for key, value in asdict(ap).items()
                                                       if key != 'passphrase'})
        self.sequence += 1
        run = {'label': f'{label}-{self.id}-{self.sequence}', 'agent': ctx.remote + '/wifi_client.py',
               # The session token names root-owned DUT paths; it is no credential.
               'session': uuid.uuid4().hex, 'begun': False, 'held': False, 'files': []}
        try:
            if not self.uploaded:
                script = (AGENTS_ROOT / 'wifi.py').read_bytes()
                with self.step('Upload the bounded Wi-Fi scenario runner'):
                    ctx.shell.upload(run['agent'], script, 'wifi-upload')
                self.uploaded = True
            if payload:
                run['helper'] = ctx.remote + f'/wifi-link-{self.id}-{self.sequence}.py'
                run['files'].append(run['helper'])
                with self.step('Upload the interface-bound payload helper'):
                    ctx.shell.upload(run['helper'], (AGENTS_ROOT / 'network_link.py').read_bytes(),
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
            yield run, WifiConnection(**result['connections'][0]), deadline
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

    def _wait_down(self, run, deadline, disturbance):
        with self.step('Wait until the DUT reports the Wi-Fi link down'):
            seconds = self._budget(deadline, 'wait-down', 30)
            down = self._agent(run['agent'], '--wait-down', {'session': run['session'], 'timeout': seconds},
                               run['label'] + '-wait-down', seconds + SSH_MARGIN)
            if down.get('status') != 'passed' or down.get('link') != 'down' or down.get('carrier') == '1':
                raise Failure(f'Wi-Fi link did not go down {disturbance}: '
                              + str(down.get('error', 'no link-down observation')))
            return down

    def _wait_up(self, run, deadline, down):
        with self.step('Wait until the DUT rejoins the same network by itself'):
            seconds = self._budget(deadline, 'wait-up', 90)
            up = self._agent(run['agent'], '--wait-up', {'session': run['session'], 'timeout': seconds},
                             run['label'] + '-wait-up', seconds + SSH_MARGIN)
            if up.get('status') != 'passed' or up.get('link') != 'up':
                raise Failure('DUT did not rejoin the same Wi-Fi network by itself: '
                              + str(up.get('error', 'no link-up observation')))
        interruption = LinkInterruption(carrier=down['carrier'], down_seconds=down['seconds'],
                                        recovery_seconds=up['seconds'], rescan_requests=up['rescan_requests'])
        self.attach('Wi-Fi link interruption', asdict(interruption))
        return WifiConnection(**up['connection']), interruption

    @staticmethod
    def _budget(deadline, stage, cap):
        """Seconds a stage may take: its own cap or what is left of the scenario budget."""
        left = deadline - time.monotonic()
        if left < MINIMUM_STAGE_SECONDS:
            raise Failure(f'Wi-Fi scenario budget of {SCENARIO_SECONDS} s exhausted before {stage}')
        return int(min(cap, left))

    def _agent(self, agent, mode, request, label, timeout):
        """One call of the uploaded Wi-Fi agent; only the begin request carries a credential."""
        ctx = self.context
        argv = ['sudo', '-n', 'python3', agent] + ([mode] if mode else [])
        response = ctx.shell.run(argv, label, input=json.dumps(request).encode(), timeout=timeout, check=False)
        result = json_reply(response.stdout, label)
        write_json(ctx.output / (label + '.json'), result)
        self.attach('Wi-Fi agent reply: ' + (mode or 'begin').removeprefix('--'), result)
        if response.returncode and result.get('status') in ('passed', 'held'):
            return {'status': 'failed', 'error': 'DUT helper exited ' + str(response.returncode)}
        return result

    def _exchange(self, router, run, connection, gateway, stage, deadline):
        """One fresh-nonce exchange: the DUT listens on its Wi-Fi address, the router fetches."""
        ctx = self.context
        nonce = uuid.uuid4().hex
        label = run['label'] + '-' + stage.replace(' ', '-')
        result_path = ctx.remote + '/wifi-link-' + nonce + '.jsonl'
        request = {'interface': connection.interface, 'address': connection.address,
                   'remote_address': gateway, 'nonce': nonce}
        command = shlex.join(['sudo', '-n', 'python3', run['helper'], 'http-server', json.dumps(request)])
        command += ' > ' + shlex.quote(result_path)
        with self.step('Exchange 256 KiB of reference data in each direction with the access point router'):
            readiness = self._budget(deadline, stage, 8)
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
            reference = reference_digests(nonce)
            transfer = PayloadTransfer(nonce=nonce, address=connection.address,
                                       upload_bytes=server.get('upload_bytes'),
                                       download_bytes=server.get('download_bytes'),
                                       upload_sha256=server.get('upload_sha256'),
                                       download_sha256=server.get('download_sha256'),
                                       reference_upload_sha256=reference[0], reference_download_sha256=reference[1])
            self.attach('Wi-Fi payload exchange', {'router': client, 'dut': server, 'reference': reference})
            with self.step('Verify both ends confirm the complete exchange and the DUT checksums match the reference'):
                if (client.get('status') != 'passed' or server.get('status') != 'passed'
                        or client.get('nonce') != nonce or server.get('nonce') != nonce
                        or client.get('address') != connection.address
                        or {client.get(key) for key in ('upload_bytes', 'download_bytes')} != {PAYLOAD_BYTES}
                        or {transfer.upload_bytes, transfer.download_bytes} != {PAYLOAD_BYTES}
                        or (transfer.upload_sha256, transfer.download_sha256) != reference):
                    raise Failure('Wi-Fi payload checksum mismatch or incomplete exchange in the ' + stage)
            # The budget bounds the end of an exchange too: one that completes late does not pass.
            if time.monotonic() > deadline:
                raise Failure(f'Wi-Fi scenario budget of {SCENARIO_SECONDS} s exhausted during the {stage}')
        return transfer

    def _restore(self, run):
        """Release the held DUT session and remove this run's files.

        Returns the problems found and whether any of them was a lost DUT transport.
        Runs once the begin call was attempted, outside the scenario budget.
        """
        ctx = self.context
        problems, lost = [], False
        if run['begun']:
            try:
                with self.step('Release the held Wi-Fi session and verify the DUT Wi-Fi settings are restored'):
                    result = self._agent(run['agent'], '--release', {'session': run['session']},
                                         run['label'] + '-release', 120)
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
                    ctx.shell.run(['rm', '-f', *run['files']], run['label'] + '-cleanup', timeout=10)
            except Failure as error:
                lost = lost or isinstance(error, ConnectionLost)
                problems.append('DUT payload helper files were not removed: ' + str(error))
        return problems, lost
