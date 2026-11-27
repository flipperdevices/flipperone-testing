"""RouterOS operations for the tests that exchange payloads over Wi-Fi."""
from contextlib import contextmanager
from ipaddress import IPv4Address, IPv4Interface
import re
import time
from uuid import uuid4

import httpx

from fone_testing.runtime.errors import Failure


AP_MENU = '/interface/wifi'
TEST_BRIDGE = 'fo-wifi-test'
TEST_GATEWAY = '172.31.250.1'
TEST_SUBNET = '172.31.250.0/24'
RADIOS = {'2ghz': 'wifi2', '5ghz': 'wifi1'}
SECURITY = {
    'open': ('', 'disabled'), 'wpa2': ('wpa2-psk', 'allowed'), 'wpa3': ('wpa3-psk', 'required'),
    'wpa2-wpa3': ('wpa2-psk,wpa3-psk', 'allowed'), 'owe': ('owe', 'required'),
}
CHUNK_BYTES = 16 * 1024
CHUNKS = 16
LEASE_MENU = '/ip/dhcp-server/lease'


def security_fields(security, passphrase):
    auth, pmf = SECURITY[security]
    return {'security.authentication-types': auth, 'security.management-protection': pmf,
            'security.passphrase': passphrase, 'security.encryption': 'ccmp', 'security.wps': 'disable'}


def chunk(nonce, direction, index):
    return (f'{nonce}{direction}{index}:' * 512)[:CHUNK_BYTES]


def remove_owned(rest, menu, owner):
    records = rest.get(menu, params={'comment': owner, '.proplist': '.id,comment'})
    for record in records:
        if record.get('comment') == owner:
            rest.delete(f"{menu}/{record['.id']}")


@contextmanager
def temporary_record(rest, menu, fields):
    owner = 'fo-system-testing/rest/' + uuid4().hex
    try:
        record = rest.create(menu, {**fields, 'comment': owner})
        yield f"{menu}/{record['.id']}"
    finally:
        # Search by ownership even if a write completed without a reply.
        remove_owned(rest, menu, owner)


class WifiRouter:
    """Manage a test station and use RouterOS Fetch as the payload peer."""

    def __init__(self, rest, register_secret):
        self.rest = rest
        self.register_secret = register_secret
        self._resources = []
        self._enabled_station = None
        self.station = None
        self._expected_station = None

    def close(self):
        if self._enabled_station:
            # Keep the VRF and firewall in place if the station cannot be disabled.
            self._disable_station(self._enabled_station)
        errors = []
        for menu, owner in reversed(self._resources):
            try:
                remove_owned(self.rest, menu, owner)
            except httpx.HTTPError as error:
                errors.append(error)
        if errors:
            raise Failure('Could not remove temporary MikroTik station resources') from errors[0]

    def _create(self, menu, fields):
        owner = 'fo-system-testing/rest/' + uuid4().hex
        self._resources.append((menu, owner))
        record = self.rest.create(menu, {**fields, 'comment': owner})
        return f"{menu}/{record['.id']}"

    def require_fetch(self):
        mode = self.rest.get('/system/device-mode', params={'.proplist': 'fetch'})
        if isinstance(mode, list) and len(mode) == 1:
            mode = mode[0]
        if not isinstance(mode, dict) or mode.get('fetch') not in ('true', 'yes', True):
            raise Failure('MikroTik payload exchange requires Fetch enabled in RouterOS Device Mode')

    def _first_rule(self, menu):
        rules = self.rest.get(menu, params={'.proplist': '.id,dynamic'})
        return next(({'place-before': row['.id']} for row in rules if row.get('dynamic') != 'true'), {})

    def _station_rules(self, vrf):
        for ipv6, menu in ((False, '/ip/firewall/filter'), (True, '/ipv6/firewall/filter')):
            anchor = self._first_rule(menu)
            rules = [
                {'chain': 'input', 'action': 'drop', 'in-interface': vrf},
                {'chain': 'forward', 'action': 'drop', 'in-interface': vrf},
                {'chain': 'forward', 'action': 'drop', 'out-interface': vrf},
            ]
            if not ipv6:
                rules[:0] = [
                    {'chain': 'input', 'action': 'accept', 'in-interface': vrf,
                     'protocol': 'udp', 'src-port': 67, 'dst-port': 68},
                    {'chain': 'input', 'action': 'accept', 'in-interface': vrf,
                     'connection-state': 'established,related'},
                ]
            for rule in rules:
                self._create(menu, {**rule, **anchor})

    def _disable_station(self, path):
        try:
            self.rest.update(path, {'disabled': True})
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise

    def connect_station(self, ssid, *, band, bssid, dhcp_server, security='wpa2',
                        passphrase='', timeout=30, masked=True):
        bssid, dhcp_server = bssid.lower(), str(IPv4Address(dhcp_server))
        if masked and passphrase:
            self.register_secret(passphrase)
        suffix = uuid4().hex[:12]
        name, vrf = f'fo-rest-sta-{suffix}', f'fo-rest-vrf-{suffix}'
        path = self._create(AP_MENU, {
            'name': name, 'master-interface': RADIOS[band], 'disabled': True,
            'configuration.mode': 'station', 'configuration.ssid': ssid,
            'datapath.bridge': 'none', 'configuration.station-roaming': False,
            **security_fields(security, passphrase),
        })
        main, = self.rest.get('/ip/vrf', params={'name': 'main', '.proplist': '.id'})
        self._create('/ip/vrf', {
            'name': vrf, 'interfaces': name, 'place-before': main['.id'],
        })
        deadline = time.monotonic() + 2
        while not self.rest.get('/interface', params={'name': vrf, '.proplist': '.id'}):
            if time.monotonic() >= deadline:
                raise Failure('MikroTik station VRF interface did not appear')
            time.sleep(.1)
        self._station_rules(vrf)
        dhcp = self._create('/ip/dhcp-client', {
            'interface': name, 'add-default-route': False, 'use-peer-dns': False,
            'use-peer-ntp': False, 'disabled': False,
        })
        self._enabled_station = path
        self.rest.update(path, {'disabled': False})
        self.station = name, vrf, dhcp
        deadline = time.monotonic() + timeout
        while True:
            result = self._station_identity()
            if result['bssid'] and result['bssid'] != bssid:
                raise Failure('MikroTik station associated with another BSSID')
            if result['dhcp_server'] and result['dhcp_server'] != dhcp_server:
                raise Failure('MikroTik station obtained DHCP from another server')
            if all(result[key] for key in ('bssid', 'dhcp_server', 'address')):
                self._expected_station = result.copy()
                return result
            if time.monotonic() >= deadline:
                raise Failure('MikroTik station did not associate and obtain DHCP')
            time.sleep(.5)

    def _station_identity(self):
        name, vrf, dhcp = self.station
        tables = self.rest.get('/ip/vrf', params={'name': vrf, '.proplist': 'interfaces'})
        ports = self.rest.get('/interface/bridge/port', params={'interface': name, '.proplist': '.id'})
        if len(tables) != 1 or tables[0].get('interfaces') != name or ports:
            raise Failure('MikroTik station is outside its isolated VRF')
        peers = self.rest.get('/interface/wifi/registration-table', params={
            'interface': name, 'authorized': 'true', '.proplist': 'mac-address',
        })
        lease = self.rest.get(dhcp, params={'.proplist': 'status,dhcp-server,address'})
        return {
            'bssid': peers[0]['mac-address'].lower() if len(peers) == 1 else '',
            'address': lease.get('address', '') if lease['status'] == 'bound' else '',
            'dhcp_server': lease.get('dhcp-server', '') if lease['status'] == 'bound' else '',
        }

    def _exchange(self, *, destination, source, port, nonce, vrf=None):
        if type(port) is not int or not 1024 <= port <= 65535 or not re.fullmatch('[a-f0-9]{32}', nonce):
            raise ValueError('Invalid Wi-Fi exchange port or nonce')
        target, source = IPv4Address(destination), IPv4Address(source)
        routing = {'address': '@' + vrf} if vrf else {}
        deadline = time.monotonic() + 30
        for index in range(CHUNKS):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure('MikroTik payload exchange timed out')
            result = self.rest.command('/tool/fetch', {
                **routing, 'url': f'http://{target}:{port}/{nonce}/{index}', 'src-address': str(source),
                'http-method': 'post', 'http-data': chunk(nonce, 'u', index),
                'http-header-field': 'Content-Type:application/octet-stream', 'http-max-redirect-count': 0,
                'idle-timeout': '2s', 'output': 'user',
            }, timeout=min(4, remaining))
            reports = result if isinstance(result, list) else [result]
            if not any(isinstance(row, dict) and row.get('status') == 'finished'
                       and row.get('data') == chunk(nonce, 'd', index)
                       for row in reports):
                raise Failure('MikroTik received an incomplete or mismatched Wi-Fi payload')
        return {'status': 'passed', 'nonce': nonce, 'upload_bytes': CHUNKS * CHUNK_BYTES,
                'download_bytes': CHUNKS * CHUNK_BYTES}

    def station_exchange(self, *, port, nonce):
        if self._expected_station is None:
            raise Failure('MikroTik station has no verified association and DHCP lease')
        station = self._station_identity()
        if station != self._expected_station:
            raise Failure('MikroTik station lost its association or DHCP lease')
        result = self._exchange(destination=station['dhcp_server'], source=IPv4Interface(station['address']).ip,
                                port=port, nonce=nonce, vrf=self.station[1])
        if self._station_identity() != station:
            raise Failure('MikroTik station changed association or lease during transfer')
        return {**result, **station}

    def ap_exchange(self, *, address, gateway, port, nonce):
        leases = self.rest.get(LEASE_MENU, params={
            'server': TEST_BRIDGE, 'address': address, 'dynamic': 'true', 'status': 'bound',
            '.proplist': '.id,address,mac-address,status',
        })
        if len(leases) != 1 or leases[0]['address'] != address:
            raise Failure('Wi-Fi exchange address has no unique bound test DHCP lease')
        menu = '/ip/firewall/filter'
        with temporary_record(self.rest, menu, {
            **self._first_rule(menu), 'chain': 'input', 'action': 'accept',
            'in-interface': TEST_BRIDGE, 'connection-state': 'established,related',
            'protocol': 'tcp', 'src-address': address, 'dst-address': gateway, 'src-port': port,
        }):
            result = self._exchange(destination=address, source=gateway, port=port, nonce=nonce)
        lease = self.rest.get(f"{LEASE_MENU}/{leases[0]['.id']}",
                              params={'.proplist': '.id,address,mac-address,status'})
        if lease != leases[0]:
            raise Failure('Wi-Fi DHCP lease changed during transfer')
        return {**result, 'address': address}
