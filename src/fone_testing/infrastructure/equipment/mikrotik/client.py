"""A bounded client for the installed RouterOS Wi-Fi broker, never a router shell.

The CI account has ssh/read only. The installed broker checks ownership and
implements the small write API; fixture teardown is backed by a router watchdog.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid
from types import SimpleNamespace

from fone_testing.runtime.steps import step
from fone_testing.runtime.component import Component


class RouterError(RuntimeError):
    pass


def ros_string(value: str) -> str:
    """Encode *every* UTF-8 byte, including $, quotes, backslashes and newlines."""
    return '"' + ''.join(f'\\{byte:02X}' for byte in value.encode('utf-8')) + '"'


class SSHTransport:
    def __init__(self, host, username, identity, known_hosts, *, timeout=20):
        if not re.fullmatch(r'[a-zA-Z0-9_.:-]+', host) or host.startswith('-'):
            raise ValueError('Invalid MikroTik host')
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', username):
            raise ValueError('Invalid MikroTik username')
        self.argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                     '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=5',
                     '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2',
                     '-o', 'UserKnownHostsFile=' + str(Path(known_hosts).resolve()),
                     '-i', str(Path(identity).resolve()), username + '@' + host]
        self.timeout = timeout

    @classmethod
    def from_environment(cls):
        names = ('FONE_WIFI_HOST', 'FONE_WIFI_USER', 'FONE_WIFI_IDENTITY', 'FONE_WIFI_KNOWN_HOSTS')
        missing = [name for name in names if not os.environ.get(name)]
        if missing:
            raise RouterError('Wi-Fi test infrastructure is required: missing ' + ', '.join(missing))
        for name in names[2:]:
            if not Path(os.environ[name]).is_file():
                raise RouterError(name + ' must name a provisioned file outside test-results')
        return cls(*(os.environ[name] for name in names))

    def __call__(self, request):
        encoded = ros_string(json.dumps(request, ensure_ascii=False, separators=(',', ':')))
        command = (f':global foWifiRequest {encoded}; '
                   '/system script run fo-wifi-control use-script-permissions')
        try:
            proc = subprocess.run([*self.argv, command], capture_output=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired):
            # Never include the request or subprocess exception: they contain the PSK.
            raise RouterError('MikroTik SSH request failed or timed out; watchdog remains armed') from None
        if proc.returncode:
            raise RouterError('MikroTik SSH failed; check pinned host key and CI account')
        for line in reversed(proc.stdout.decode(errors='replace').splitlines()):
            if line.startswith('FO_WIFI '):
                try:
                    response = json.loads(line[8:])
                except ValueError:
                    break
                if response.get('request') == request['request']:
                    return response
        # RouterOS sometimes returns exit 0 for script errors. Require the envelope.
        raise RouterError('MikroTik returned no matching broker response; watchdog remains armed')


@dataclass
class AccessPoint:
    name: str
    ssid: str
    band: str
    security: str
    passphrase: str = field(default='', repr=False)
    hidden: bool = False
    enabled: bool = True
    bssid: str = ''


def validate_settings(ssid, band, security, passphrase, hidden, enabled):
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32 or '\x00' in ssid:
        raise ValueError('SSID must contain 1..32 UTF-8 bytes and no NUL')
    if band not in ('2ghz', '5ghz'):
        raise ValueError('band must be 2ghz or 5ghz')
    if security not in ('open', 'wpa2', 'wpa3', 'wpa2-wpa3', 'owe'):
        raise ValueError('Unsupported AP security mode')
    if not isinstance(passphrase, str):
        raise ValueError('Invalid passphrase')
    if security in ('open', 'owe'):
        if passphrase:
            raise ValueError('This security mode has no passphrase')
    elif not re.fullmatch(r'[ -~]{8,63}', passphrase):
        raise ValueError('Passphrase must contain 8..63 printable ASCII characters')
    if type(hidden) is not bool or type(enabled) is not bool:
        raise ValueError('hidden and enabled must be booleans')


class MikroTik(Component):
    """One exclusive, expiring router lease for its virtual Wi-Fi interfaces.

    Channels/country/physical radio state are intentionally not exposed: all
    virtual APs share the channel of their physical radio. No snapshot restore
    can overwrite an administrator's concurrent changes to the rest of the router.
    """
    def __init__(self, transport, *, ttl=300, register_secret=None, reporting=None):
        super().__init__(SimpleNamespace(reporting=reporting))
        if type(ttl) is not int or not 30 <= ttl <= 900:
            raise ValueError('Wi-Fi lease TTL must be between 30 and 900 seconds')
        self.transport, self.ttl = transport, ttl
        self.token = uuid.uuid4().hex
        self.register_secret = register_secret or (lambda _: None)
        self.aps = {}
        self.acquired = False
        self.info = None

    def _call(self, operation, **settings):
        request = dict(operation=operation, token=self.token, request=uuid.uuid4().hex, **settings)
        response = self.transport(request)
        if response.get('request') != request['request'] or response.get('ok') is not True:
            # Server messages are fixed strings; never echo request data or PSKs.
            raise RouterError('Wi-Fi broker rejected ' + operation + ': ' + str(response.get('error', 'invalid response')))
        result = response.get('result', {})
        if not isinstance(result, dict):
            raise RouterError('Wi-Fi broker returned an invalid result for ' + operation)
        return result

    @step('Acquire an exclusive temporary Wi-Fi AP lease')
    def __enter__(self):
        try:
            self.info = self._call('acquire', ttl=self.ttl)
            self.acquired = True
            return self
        except BaseException:
            # Acquire can commit before an SSH response is lost. Release our own
            # token even on setup failure; a foreign active token is never stolen.
            try:
                self._call('release')
            except Exception:
                pass
            raise

    def __exit__(self, *_):
        self.close()

    def _require_lease(self):
        if not self.acquired:
            raise RouterError('Use MikroTik inside its fixture or context manager')

    @step('Create temporary {security} access point {ssid} on {band}')
    def create(self, ssid, *, band='2ghz', security='wpa2', passphrase='', hidden=False, enabled=True):
        self._require_lease()
        validate_settings(ssid, band, security, passphrase, hidden, enabled)
        if passphrase:
            self.register_secret(passphrase)
        # The server derives the interface name from this nonce, never from SSID.
        result = self._call('create', ssid=ssid, band=band, security=security,
                            passphrase=passphrase, hidden=hidden, enabled=enabled)
        ap = AccessPoint(**{key: result[key] for key in ('name', 'bssid')}, ssid=ssid,
                         band=band, security=security, passphrase=passphrase, hidden=hidden, enabled=enabled)
        self.aps[ap.name] = ap
        ap._controller = self
        self.attach('Created access point', self._public_settings(ap))
        return ap

    @staticmethod
    def _public_settings(ap):
        return {name: getattr(ap, name) for name in
                ('name', 'ssid', 'bssid', 'band', 'security', 'hidden', 'enabled')}

    def _owned(self, ap):
        self._require_lease()
        if not isinstance(ap, AccessPoint) or self.aps.get(ap.name) is not ap:
            raise ValueError('Access point does not belong to this fixture')

    @step('Reconfigure an owned Wi-Fi access point')
    def update(self, ap, **changes):
        self._owned(ap)
        allowed = {'ssid', 'band', 'security', 'passphrase', 'hidden', 'enabled'}
        if changes.keys() - allowed:
            raise ValueError('Unsupported AP settings: ' + ', '.join(sorted(changes.keys() - allowed)))
        settings = {key: changes.get(key, getattr(ap, key)) for key in allowed}
        validate_settings(**settings)
        if settings['passphrase']:
            self.register_secret(settings['passphrase'])
        result = self._call('update', name=ap.name, **settings)
        for key, value in settings.items():
            setattr(ap, key, value)
        ap.bssid = result['bssid']
        self.attach('Updated access point', self._public_settings(ap))
        return ap

    @step('Remove an owned Wi-Fi access point')
    def remove(self, ap):
        self._owned(ap)
        self._call('remove', name=ap.name)
        del self.aps[ap.name]

    @step('Read the temporary Wi-Fi AP lease state')
    def status(self):
        self._require_lease()
        return self._call('status')

    @step('Connect the leased MikroTik station to the DUT access point')
    def connect_station(self, ssid, *, band, bssid, dhcp_server, security='wpa2',
                        passphrase='', timeout=30, masked=True):
        self._require_lease()
        if self.info.get('station') is not True:
            raise RouterError('MikroTik broker does not support station mode')
        validate_settings(ssid, band, security, passphrase, False, True)
        if not isinstance(bssid, str) or not re.fullmatch(r'[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}', bssid):
            raise ValueError('Expected an AP BSSID')
        if not 1 <= timeout <= 60:
            raise ValueError('Station timeout must be between 1 and 60 seconds')
        bssid = bssid.lower()
        server = str(ipaddress.IPv4Address(dhcp_server))
        # A key the product ships by default is an ordinary word: masking it everywhere
        # would hide that word in the whole report. It is still never logged or attached.
        if passphrase and masked:
            self.register_secret(passphrase)
        self._call('station-connect', ssid=ssid, band=band, security=security, passphrase=passphrase)
        deadline = time.monotonic() + timeout
        while True:
            result = self._call('station-status')
            if result.get('bssid') and result['bssid'].lower() != bssid:
                raise RouterError('MikroTik station associated with another BSSID')
            if result.get('dhcp_server') and result['dhcp_server'] != server:
                raise RouterError('MikroTik station obtained DHCP from another server')
            if result.get('bssid') and result.get('dhcp_server') and result.get('address'):
                result['bssid'] = bssid
                self.attach('MikroTik station association and DHCP lease', result)
                return result
            if time.monotonic() >= deadline:
                raise RouterError('MikroTik station did not associate and obtain DHCP; check AP channel and security')
            time.sleep(0.5)

    @step('Exchange finite payloads through the leased MikroTik station')
    def station_exchange(self, *, port, nonce):
        self.require_station_fetch()
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError('Invalid station exchange port')
        if not isinstance(nonce, str) or not re.fullmatch(r'[a-f0-9]{32}', nonce):
            raise ValueError('Invalid station exchange nonce')
        result = self._call('station-exchange', port=port, nonce=nonce)
        if 'bssid' in result:
            result['bssid'] = result['bssid'].lower()
        return result

    @step('Verify the MikroTik broker can join an access point and fetch through it')
    def require_station_fetch(self):
        self._require_lease()
        if self.info.get('station') is not True:
            raise RouterError('MikroTik broker does not support station mode')
        if self.info.get('fetch') is not True:
            raise RouterError('MikroTik station payload check requires Fetch enabled in RouterOS Device Mode')

    @step('Verify the MikroTik broker can exchange payloads with a station of its access point')
    def require_ap_exchange(self):
        self._require_lease()
        if self.info.get('ap_exchange') is not True:
            raise RouterError('MikroTik broker lacks the ap-exchange operation; an administrator must upgrade '
                              'it with provision --upgrade (see docs/automation/wifi.md)')
        if self.info.get('fetch') is not True:
            raise RouterError('MikroTik access point payload check requires Fetch enabled in RouterOS Device Mode')

    @step('Exchange finite payloads with a station of the leased access point')
    def ap_exchange(self, *, address, port, nonce):
        self.require_ap_exchange()
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError('Invalid access point exchange port')
        if not isinstance(nonce, str) or not re.fullmatch(r'[a-f0-9]{32}', nonce):
            raise ValueError('Invalid access point exchange nonce')
        if not isinstance(address, str):
            raise ValueError('Invalid access point exchange address')
        try:
            station = ipaddress.IPv4Address(address)
        except ValueError:
            raise ValueError('Invalid access point exchange address') from None
        subnet = ipaddress.IPv4Network(self.info['subnet'])
        if (station not in subnet or station in (subnet.network_address, subnet.broadcast_address)
                or station == ipaddress.IPv4Address(self.info['gateway'])):
            raise ValueError('Access point exchange address must be a station in the test subnet')
        return self._call('ap-exchange', address=str(station), port=port, nonce=nonce)

    @step('Ping the DUT DHCP server through the leased MikroTik station')
    def station_ping(self):
        self._require_lease()
        return self._call('station-ping')

    @step('Renew the bounded Wi-Fi AP lease')
    def renew(self):
        self._require_lease()
        return self._call('renew', ttl=self.ttl)

    @step('Restore the router by releasing owned test Wi-Fi resources')
    def close(self):
        if self.acquired:
            # No suite deadline here: restoration gets its own bounded SSH call.
            # The broker refuses any request while its 15 s watchdog job is running;
            # release is idempotent, so that brief refusal is retried.
            for attempt in range(3):
                try:
                    self._call('release')
                    break
                except RouterError as error:
                    if attempt == 2 or 'failed at request-validation' not in str(error):
                        raise
                    time.sleep(2)
            self.acquired = False
            self.aps.clear()
