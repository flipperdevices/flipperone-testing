"""DUT shell fake for Wi-Fi transfer tests."""
from contextlib import contextmanager
import hashlib
import json
import re
import shlex
import subprocess
from types import SimpleNamespace

from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.runtime.paths import AGENTS_ROOT

PAYLOAD_BYTES = 256 * 1024
CHUNK_BYTES = 16 * 1024
GATEWAY = '172.31.250.1'
SESSION = re.compile(r'[0-9a-f]{32}')


def chunk_digests(nonce):
    """SHA-256 of the 16 upload and 16 download chunks the DUT http-server mode exchanges."""
    upload, download = hashlib.sha256(), hashlib.sha256()
    for index in range(PAYLOAD_BYTES // CHUNK_BYTES):
        upload.update((f'{nonce}u{index}:'.encode() * 512)[:CHUNK_BYTES])
        download.update((f'{nonce}d{index}:'.encode() * 512)[:CHUNK_BYTES])
    return upload.hexdigest(), download.hexdigest()


class FakeProcess:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired('listener', timeout)
        return self.returncode


class FakeStationDut:
    """The DUT shell of a Wi-Fi station transfer, bound to a FakeRouter.

    Association follows the router: disabling the owned AP drops the station and
    enabling it lets the held profile rejoin with a new DHCP address. Replies have
    the shapes of agents/linux/wifi.py and network_link.py. Each knob breaks one
    contract: ``corrupt`` holds (exchange, 'upload'|'download') pairs whose DUT digest
    is wrong, ``sticky_link`` keeps the association while the AP is disabled,
    ``never_returns`` keeps it down after the AP is enabled, ``fail_begin`` and
    ``fail_release`` make those agent calls fail, ``fail_remove`` makes ``rm`` exit
    nonzero and leave the files in place. ``connection_lost`` names the commands at
    which the SSH transport is gone: an agent mode (``begin`` for the stdin-only
    call), ``cat`` or ``rm``.
    """

    def __init__(self, router, *, log=None, corrupt=(), sticky_link=False, never_returns=False,
                 fail_begin=False, fail_release=False, fail_remove=False, connection_lost=()):
        router.dut = self
        self.router = router
        self.log = [] if log is None else log
        self.corrupt = set(corrupt)
        self.sticky_link = sticky_link
        self.never_returns = never_returns
        self.fail_begin = fail_begin
        self.fail_release = fail_release
        self.fail_remove = fail_remove
        self.connection_lost = set(connection_lost)
        self.calls = []
        self.files = {}
        self.sessions = {}
        self.network = None
        self.associated = False
        self.address = None
        self.leases = iter(f'172.31.250.{host}' for host in range(10, 200))
        self.listeners = {}
        self.exchanges = 0

    # Shell interface used by WifiClient.
    def upload(self, path, contents, label):
        self.calls.append({'kind': 'upload', 'argv': [path], 'stdin': None, 'label': label})
        self.log.append('upload')
        self.files[path] = contents

    def run(self, argv, label, timeout=60, input=None, check=True):
        self.calls.append({'kind': 'run', 'argv': list(argv), 'stdin': input, 'label': label, 'timeout': timeout})
        agent = argv[:3] == ['sudo', '-n', 'python3'] and argv[3].endswith('/wifi_client.py')
        point = (argv[4] if len(argv) > 4 else 'begin') if agent else argv[0]
        if point in self.connection_lost:
            # Like the real shell: SSH exit 255 raises whatever ``check`` says.
            raise ConnectionLost('DUT SSH connection failed (exit 255); see sanitized command evidence')
        if argv[:3] == ['sudo', '-n', 'python3'] and argv[3].endswith('/wifi_client.py'):
            if self.files.get(argv[3]) != (AGENTS_ROOT / 'wifi.py').read_bytes():
                return self._reply({'status': 'failed', 'error': 'python3: agent not uploaded'})
            mode = argv[4] if len(argv) > 4 else None
            request = json.loads(input)
            handler = {None: self._begin, '--wait-down': self._wait_down, '--wait-up': self._wait_up,
                       '--release': self._release}[mode]
            return self._reply(handler(request))
        if argv[0] == 'cat':
            data = self.files.get(argv[1])
            return SimpleNamespace(returncode=0 if data is not None else 1, stdout=data or b'')
        if argv[:2] == ['rm', '-f']:
            if self.fail_remove:
                # Like the real shell: a checked command that exits nonzero raises.
                if check:
                    raise Failure(label + ': exit 1: rm: cannot remove: Read-only file system')
                return SimpleNamespace(returncode=1, stdout=b'')
            for path in argv[2:]:
                self.files.pop(path, None)
            return SimpleNamespace(returncode=0, stdout=b'')
        raise AssertionError('Unexpected DUT command: ' + shlex.join(argv))

    @contextmanager
    def background(self, argv, label, timeout, **shown):
        self.calls.append({'kind': 'background', 'argv': list(argv), 'stdin': None, 'label': label,
                           'timeout': timeout})
        process = FakeProcess()
        command = shlex.split(argv[2])
        assert argv[:2] == ['sh', '-c'] and command[-2] == '>', argv
        helper, mode, request, path = command[3], command[4], json.loads(command[5]), command[-1]
        if (self.files.get(helper) != (AGENTS_ROOT / 'network_link.py').read_bytes() or mode != 'http-server'
                or request.get('interface') != 'wlan0' or request.get('remote_address') != GATEWAY
                or not self.associated or request.get('address') != self.address):
            # Binding to an absent address or interface fails before listening.
            self.files[path] = b'{"status": "failed", "error": "OSError: cannot bind"}\n'
            process.returncode = 1
        else:
            port = 40000 + len(self.listeners)
            self.listeners[port] = {'nonce': request['nonce'], 'path': path, 'process': process,
                                    'address': request['address']}
            self.files[path] = json.dumps({'status': 'listening', 'port': port}).encode() + b'\n'
        try:
            yield process
        finally:
            if process.returncode is None:
                process.returncode = -15

    # Hooks called by FakeRouter.
    def ap_updated(self, name):
        if self.network is None or name != self.network['name']:
            return
        record = self.router.records[name]
        enabled = not record['disabled']
        original_ssid = record['configuration.ssid'] == self.network['ssid']
        self.log.append('ap-renamed' if not original_ssid else 'ap-enabled' if enabled else 'ap-disabled')
        available = enabled and original_ssid
        if not available and not self.sticky_link:
            self.associated = False
        elif available and not self.associated and not self.never_returns and self._held():
            # NetworkManager re-activates the held autoconnect profile; DHCP may give another address.
            self.associated = True
            self.address = next(self.leases)

    def serve_fetch(self, address, port, nonce, index, data):
        if not self.associated or address != self.address:
            return 'ap-exchange-client'
        listener = self.listeners.get(port)
        if listener is None or listener['nonce'] != nonce or listener['process'].returncode is not None:
            return 'ap-exchange-fetch'
        if data != (f'{nonce}u{index}:' * 512)[:CHUNK_BYTES]:
            return 'ap-exchange-payload'
        chunk = (f'{nonce}d{index}:' * 512)[:CHUNK_BYTES]
        if index != 15:
            return chunk
        self.exchanges += 1
        self.log.append('exchange')
        upload, download = chunk_digests(nonce)
        if (self.exchanges, 'upload') in self.corrupt:
            upload = hashlib.sha256(b'corrupted ' + upload.encode()).hexdigest()
        if (self.exchanges, 'download') in self.corrupt:
            download = hashlib.sha256(b'corrupted ' + download.encode()).hexdigest()
        final = {'status': 'passed', 'nonce': nonce, 'upload_bytes': PAYLOAD_BYTES, 'download_bytes': PAYLOAD_BYTES,
                 'upload_sha256': upload, 'download_sha256': download}
        self.files[listener['path']] += json.dumps(final).encode() + b'\n'
        listener['process'].returncode = 0
        return chunk

    # Agent modes.
    @staticmethod
    def _reply(result):
        code = 0 if result['status'] in ('passed', 'held') else 1
        return SimpleNamespace(returncode=code, stdout=b'Welcome to Flipper One\n' + json.dumps(result).encode())

    def _held(self):
        return any(state == 'held' for state in self.sessions.values())

    def _row(self, seconds):
        network = self.network
        return {'ssid': network['ssid'], 'security': network['security'], 'band': network['band'],
                'bssid': network['bssid'], 'interface': 'wlan0', 'address': self.address,
                'channel': 36 if network['band'] == '5ghz' else 6, 'seconds': seconds,
                'gateway_ping': 'passed', 'default_route_unchanged': True}

    def _begin(self, request):
        self.log.append('begin hold' if request.get('hold') is True else 'begin')
        session = request.get('session')
        if (request.get('hold') is not True or not isinstance(session, str) or not SESSION.fullmatch(session)
                or len(request['aps']) != 1):
            return {'status': 'failed', 'error': 'RuntimeError: Invalid held Wi-Fi request'}
        if self.fail_begin:
            return {'status': 'failed', 'error': 'WifiFailure: connection 1: activation and DHCP: '
                                                 'nmcli failed with exit 4 (ip-configuration)',
                    'diagnostics': {'stage': 'connection 1: activation and DHCP'}}
        ap = request['aps'][0]
        candidates = [row for row in self.router.records.values() if row['mac-address'] == ap['bssid']]
        owned = candidates[0] if len(candidates) == 1 else None
        if (owned is None or owned['disabled'] or owned['configuration.ssid'] != ap['ssid']
                or owned['security.passphrase'] != ap['passphrase']):
            return {'status': 'failed', 'error': 'WifiFailure: connection 1: directed SSID scan: '
                                                 'Requested Wi-Fi SSID/BSSID/band did not appear within 20 seconds'}
        self.network = {key: ap[key] for key in ('ssid', 'security', 'band', 'bssid')}
        self.network['name'] = owned['.id']
        self.associated = True
        self.address = next(self.leases)
        self.sessions[session] = 'held'
        return {'status': 'held', 'session': session, 'connections': [self._row(4.2)],
                'scans': [{'status': 'visible', 'ssid': ap['ssid'], 'requests': 1}]}

    def _session(self, request, mode):
        if not isinstance(request.get('session'), str) or not SESSION.fullmatch(request['session']):
            return {'status': 'failed', 'error': 'RuntimeError: Invalid Wi-Fi session token'}
        if mode != 'release' and (type(request.get('timeout')) is not int or not 1 <= request['timeout'] <= 120):
            return {'status': 'failed', 'error': 'RuntimeError: Invalid Wi-Fi wait timeout'}
        if mode != 'release' and self.sessions.get(request['session']) != 'held':
            return {'status': 'failed', 'error': 'RuntimeError: No held Wi-Fi session'}
        return None

    def _wait_down(self, request):
        self.log.append('wait-down')
        refused = self._session(request, 'down')
        if refused:
            return refused
        carrier = '1' if self.associated else '0'
        if carrier == '1':
            return {'status': 'failed',
                    'error': f'WifiFailure: Wi-Fi link stayed up for {request["timeout"]} seconds',
                    'diagnostics': {'carrier': '1', 'active_connection': 'held-profile',
                                    'bssid': self.network['bssid'], 'device_state': '100 (connected)'}}
        return {'status': 'passed', 'link': 'down', 'carrier': carrier, 'seconds': 0.6,
                'device_state': '30 (disconnected)'}

    def _wait_up(self, request):
        self.log.append('wait-up')
        refused = self._session(request, 'up')
        if refused:
            return refused
        if not self.associated or self.router.records[self.network['name']]['disabled']:
            return {'status': 'failed',
                    'error': f'WifiFailure: Wi-Fi did not rejoin the same network within {request["timeout"]} seconds',
                    'diagnostics': {'carrier': '0', 'active_connection': '', 'bssid': '',
                                    'device_state': '30 (disconnected)', 'rescan_requests': 2}}
        return {'status': 'passed', 'link': 'up', 'seconds': 7.5, 'rescan_requests': 0,
                'connection': self._row(7.5)}

    def _release(self, request):
        self.log.append('release')
        refused = self._session(request, 'release')
        if refused:
            return refused
        if self.fail_release:
            return {'status': 'failed', 'error': 'RuntimeError: original Wi-Fi state restoration failed'}
        if self.sessions.get(request['session']) != 'held':
            return {'status': 'passed', 'session': 'absent'}
        self.sessions[request['session']] = 'released'
        self.associated = False
        return {'status': 'passed', 'session': 'released',
                'restoration': {'connection_uuid': 'user-uuid', 'radio': 'enabled', 'autoconnect': 'yes',
                                'temporary_profiles_removed': 1}}
