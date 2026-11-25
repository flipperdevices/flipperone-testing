"""Stateful transport for client/fixture tests; no RouterOS or network access."""
from contextlib import contextmanager
import hashlib
import json
import re
import shlex
import subprocess
from types import SimpleNamespace

from fone_testing.infrastructure.equipment.mikrotik import RouterError
from fone_testing.platforms.linux.scenarios import RESULT_READ, scenario_file
from fone_testing.runtime.errors import ConnectionLost, Failure
from tests.framework.fakes.scenario_shell import split_guarded, split_output

PAYLOAD_BYTES = 256 * 1024
CHUNK_BYTES = 16 * 1024
GATEWAY = '172.31.250.1'
SESSION = re.compile(r'[0-9a-f]{32}')


class FakeBroker:
    def __init__(self, event=lambda _: None, *, ap_exchange=True, fetch=True):
        self.owner = None
        self.aps = {}
        self.calls = []
        self.event = event
        self.lose_response = None
        self.fail_release = False
        # A broker installed before the ap-exchange upgrade does not advertise it.
        self.ap_exchange = ap_exchange
        self.fetch = fetch
        # The station that associates with these APs (FakeStationDut binds itself).
        self.station = None

    def __call__(self, q):
        self.calls.append(q.copy())
        op = q['operation']
        result = {}
        if op == 'acquire' and self.owner is None:
            self.owner = q['token']
            result = {'gateway': GATEWAY, 'subnet': '172.31.250.0/24', 'schema': 1, 'fetch': self.fetch}
            if self.ap_exchange:
                result['ap_exchange'] = True
            self.event('wifi-acquire')
        elif op == 'release' and self.owner is None:
            pass
        elif self.owner != q['token']:
            return {'request': q['request'], 'ok': False, 'error': 'foreign lease'}
        elif op == 'release':
            self.event('wifi-release')
            if self.fail_release:
                raise RouterError('Synthetic cleanup failure; watchdog remains armed')
            self.owner = None
            self.aps.clear()
        elif op == 'create':
            name = 'fone-wifi-' + q['request'][:8]
            self.aps[name] = {**q, 'bssid': '02:00:00:00:00:' + f'{len(self.aps) + 1:02x}'}
            result = {'name': name, 'bssid': self.aps[name]['bssid']}
        elif op == 'update':
            self.aps[q['name']].update(q)
            # The broker returns the MAC of the same virtual interface.
            result = {'name': q['name'], 'bssid': self.aps[q['name']]['bssid']}
            if self.station is not None:
                self.station.ap_updated(q['name'])
        elif op == 'remove':
            del self.aps[q['name']]
        elif op == 'status':
            result = {'aps': list(self.aps)}
        elif op == 'ap-exchange':
            # The same refusals the RouterOS script returns: fixed stage names only.
            stage = None
            if not self.ap_exchange:
                stage = 'request-validation'
            elif not self.fetch:
                stage = 'ap-exchange-validation'
            elif self.station is None:
                stage = 'ap-exchange-client'
            else:
                stage = self.station.serve_fetch(q['address'], q['port'], q['nonce'])
            if stage:
                return {'request': q['request'], 'ok': False, 'error': 'operation refused or failed at ' + stage}
            result = {'status': 'passed', 'nonce': q['nonce'], 'upload_bytes': PAYLOAD_BYTES,
                      'download_bytes': PAYLOAD_BYTES, 'address': q['address']}
        if op == self.lose_response:
            self.lose_response = None
            raise RouterError('Synthetic lost SSH response')
        return {'ok': True, 'request': q['request'], 'result': result}


def chunk_digests(nonce):
    """SHA-256 of the 16 upload and 16 download chunks the DUT http-server mode exchanges."""
    upload, download = hashlib.sha256(), hashlib.sha256()
    for index in range(PAYLOAD_BYTES // CHUNK_BYTES):
        upload.update((f'{nonce}u{index}:'.encode() * 512)[:CHUNK_BYTES])
        download.update((f'{nonce}d{index}:'.encode() * 512)[:CHUNK_BYTES])
    return upload.hexdigest(), download.hexdigest()


def envelope(result):
    """The reply envelope wifi.py and network_link.py print for a flat result of these fakes.

    ``held`` is a passed envelope with ``value.held``; a failure keeps its diagnostics.
    """
    status = result['status']
    if status == 'failed':
        return {'status': 'failed', 'value': None, 'error': result['error'],
                'diagnostics': result.get('diagnostics', {}), 'steps': []}
    value = {key: item for key, item in result.items() if key != 'status'}
    if status == 'held':
        value = {'held': True, **value}
    return {'status': 'passed', 'value': value, 'error': None, 'diagnostics': {}, 'steps': []}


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
    """The DUT shell of a Wi-Fi station transfer, bound to a FakeBroker.

    Association follows the broker: disabling the owned AP drops the station and
    enabling it lets the held profile rejoin with a new DHCP address. Replies have
    the shapes of scenarios/wifi.py and network_link.py. Each knob breaks one
    contract: ``corrupt`` holds (exchange, 'upload'|'download') pairs whose DUT digest
    is wrong, ``sticky_link`` keeps the association while the AP is disabled,
    ``never_returns`` keeps it down after the AP is enabled, ``fail_begin`` and
    ``fail_release`` make those agent calls fail, ``fail_result`` makes the final read of
    a listener's result file exit nonzero and leave the file in place.
    ``connection_lost`` names the commands at which the SSH transport is gone: a
    scenario action (``begin`` for ``join``) or ``cat`` (a read of a result file, the
    final read-and-remove included). A scenario call answers like the delivery guard: 97
    until ``<dir>/wifi.py`` (``<dir>/network_link.py`` for a listener) holds today's file.
    """

    def __init__(self, broker, *, log=None, corrupt=(), sticky_link=False, never_returns=False,
                 fail_begin=False, fail_release=False, fail_result=False, connection_lost=()):
        broker.station = self
        self.broker = broker
        self.log = [] if log is None else log
        self.corrupt = set(corrupt)
        self.sticky_link = sticky_link
        self.never_returns = never_returns
        self.fail_begin = fail_begin
        self.fail_release = fail_release
        self.fail_result = fail_result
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

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        self.calls.append({'kind': 'run', 'argv': list(argv), 'stdin': input, 'label': label, 'timeout': timeout,
                           'options': options})
        guarded = split_guarded(argv)
        # The scenario launch is python3 -B <dir>/wifi.py <action>; join keeps its knob name begin.
        action = guarded.launch[3] if guarded is not None else None
        final = argv[:4] == ['sh', '-c', RESULT_READ, 'fone-scenario-result'] and len(argv) == 5
        point = {'join': 'begin'}.get(action, action) if guarded is not None else 'cat' if final else argv[0]
        if point in self.connection_lost:
            # Like the real shell: SSH exit 255 raises whatever ``check`` says.
            raise ConnectionLost('DUT SSH connection failed (exit 255); see sanitized command evidence')
        if guarded is not None:
            agent = guarded.directory + '/wifi.py'
            assert guarded.launch[:3] == ['python3', '-B', agent] and len(guarded.launch) == 4, argv
            if self.files.get(agent) != scenario_file('wifi').read_bytes():
                # The guard: absent or stale in this root, the host delivers and runs again.
                return SimpleNamespace(returncode=97, stdout=b'')
            handler = {'join': self._begin, 'wait-down': self._wait_down, 'wait-up': self._wait_up,
                       'release': self._release}[action]
            return self._reply(handler(json.loads(input)))
        if argv[0] == 'cat' and len(argv) == 2:
            data = self.files.get(argv[1])
            return SimpleNamespace(returncode=0 if data is not None else 1, stdout=data or b'')
        if final:
            if self.fail_result:
                # Like the real shell: a checked command that exits nonzero raises.
                if check:
                    raise Failure(label + ': exit 1: cat: read error: Input/output error')
                return SimpleNamespace(returncode=1, stdout=b'')
            data = self.files.pop(argv[4], None)
            return SimpleNamespace(returncode=0 if data is not None else 1, stdout=data or b'')
        raise AssertionError('Unexpected DUT command: ' + shlex.join(argv))

    @contextmanager
    def background(self, argv, label, timeout, *, input=None, **shown):
        self.calls.append({'kind': 'background', 'argv': list(argv), 'stdin': input, 'label': label,
                           'timeout': timeout, 'options': shown})
        process = FakeProcess()
        # The output wrapper around the guarded launch: python3 -B <dir>/network_link.py <mode>.
        path, guarded = split_output(argv)
        helper = guarded.directory + '/network_link.py'
        assert guarded.sudo and guarded.launch[:3] == ['python3', '-B', helper] and len(guarded.launch) == 4, argv
        mode, request = guarded.launch[3], json.loads(input)
        if path in self.files:
            # The wrapper refuses an existing result path.
            process.returncode = 96
        elif self.files.get(helper) != scenario_file('network_link').read_bytes():
            # The guard: absent or stale in this root; the wrapper removed the empty result file.
            process.returncode = 97
        elif (mode != 'http-server' or request.get('interface') != 'wlan0' or request.get('remote_address') != GATEWAY
                or not self.associated or request.get('address') != self.address):
            # Binding to an absent address or interface fails before listening.
            failed = envelope({'status': 'failed', 'error': 'OSError: cannot bind'})
            self.files[path] = json.dumps(failed).encode() + b'\n'
            process.returncode = 1
        else:
            port = 40000 + len(self.listeners)
            self.listeners[port] = {'nonce': request['nonce'], 'path': path, 'process': process,
                                    'address': request['address']}
            self.files[path] = json.dumps({'event': 'ready', 'port': port}).encode() + b'\n'
        try:
            yield process
        finally:
            if process.returncode is None:
                process.returncode = -15

    # Hooks called by FakeBroker.
    def ap_updated(self, name):
        if self.network is None or name != self.network['name']:
            return
        enabled = self.broker.aps[name]['enabled']
        self.log.append('ap-enabled' if enabled else 'ap-disabled')
        if not enabled and not self.sticky_link:
            self.associated = False
        elif enabled and not self.associated and not self.never_returns and self._held():
            # NetworkManager re-activates the held autoconnect profile; DHCP may give another address.
            self.associated = True
            self.address = next(self.leases)

    def serve_fetch(self, address, port, nonce):
        if not self.associated or address != self.address:
            return 'ap-exchange-client'
        listener = self.listeners.get(port)
        if listener is None or listener['nonce'] != nonce or listener['process'].returncode is not None:
            return 'ap-exchange-fetch'
        self.exchanges += 1
        self.log.append('exchange')
        upload, download = chunk_digests(nonce)
        if (self.exchanges, 'upload') in self.corrupt:
            upload = hashlib.sha256(b'corrupted ' + upload.encode()).hexdigest()
        if (self.exchanges, 'download') in self.corrupt:
            download = hashlib.sha256(b'corrupted ' + download.encode()).hexdigest()
        final = {'status': 'passed', 'nonce': nonce, 'upload_bytes': PAYLOAD_BYTES, 'download_bytes': PAYLOAD_BYTES,
                 'upload_sha256': upload, 'download_sha256': download}
        self.files[listener['path']] += json.dumps(envelope(final)).encode() + b'\n'
        listener['process'].returncode = 0
        return None

    # Agent modes.
    @staticmethod
    def _reply(result):
        code = 0 if result['status'] in ('passed', 'held') else 1
        return SimpleNamespace(returncode=code,
                               stdout=b'Welcome to Flipper One\n' + json.dumps(envelope(result)).encode())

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
        owned = self.broker.aps.get(ap['name'])
        if (owned is None or owned['enabled'] is not True or owned['bssid'] != ap['bssid']
                or owned['ssid'] != ap['ssid'] or owned['passphrase'] != ap['passphrase']):
            return {'status': 'failed', 'error': 'WifiFailure: connection 1: directed SSID scan: '
                                                 'Requested Wi-Fi SSID/BSSID/band did not appear within 20 seconds'}
        self.network = {key: ap[key] for key in ('name', 'ssid', 'security', 'band', 'bssid')}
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
        if not self.associated or self.broker.aps[self.network['name']]['enabled'] is not True:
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
