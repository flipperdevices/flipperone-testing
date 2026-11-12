"""Finite traffic checks on existing product links with an independent peer."""
from __future__ import annotations

from contextlib import ExitStack
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import time
import uuid

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import ConnectionLost, Failure
from fone_testing.runtime.paths import AGENTS_ROOT
from fone_testing.runtime.steps import step


def load_topology(path, kind):
    if not path:
        raise ValueError('Select --network-links-config with an explicit reserved peer topology')
    document = json.loads(Path(path).read_text())
    row = document.get(kind)
    if not isinstance(row, dict):
        raise ValueError('Network topology has no ' + kind + ' entry')
    row = dict(row)
    peer = row.get('peer')
    if not isinstance(peer, dict):
        raise ValueError('Network topology needs an independent peer')
    peer = row['peer'] = dict(peer)
    if peer.get('type') == 'mikrotik':
        # A case that starts the access point itself takes both from the running radio.
        if (kind != 'ap' or row.get('band', '2ghz') not in ('2ghz', '5ghz')
                or not isinstance(row.get('ssid', 'unset'), str) or not row.get('ssid', 'unset')):
            raise ValueError('MikroTik peer requires a 2.4 or 5 GHz DUT access point')
        for key in ('interface', 'wifi_interface'):
            if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', row.get(key, '')):
                raise ValueError('Invalid DUT access point interface')
        row['address'] = str(ipaddress.IPv4Address(row['address']))
        if ipaddress.IPv4Address(row['address']) not in ipaddress.IPv4Network(row['subnet']):
            raise ValueError('DUT AP address must belong to the expected product subnet')
        if not re.fullmatch(r'(?:FONE_TEST_AP_PSK(?:_[A-Z0-9_]{1,40})?)?', peer.get('psk_env', '')):
            raise ValueError('Invalid MikroTik passphrase environment variable')
        if 'passphrase' in peer:
            raise ValueError('Keep the access point passphrase outside the topology')
        if peer.get('psk_source', 'environment') not in ('environment', 'dut'):
            raise ValueError('Invalid MikroTik passphrase source')
        if peer.get('psk_source') == 'dut' and peer.get('psk_env'):
            raise ValueError('Select one MikroTik passphrase source')
        return row
    for section in (row, peer):
        if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', section.get('interface', '')):
            raise ValueError('Invalid data interface')
        section['address'] = str(ipaddress.IPv4Address(section['address']))
    if row['address'] == peer['address']:
        raise ValueError('Data endpoint addresses must differ')
    subnet = ipaddress.IPv4Network(row['subnet'])
    if any(ipaddress.IPv4Address(section['address']) not in subnet for section in (row, peer)):
        raise ValueError('Data addresses must belong to the expected product subnet')
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', peer.get('user', '')):
        raise ValueError('Invalid peer SSH user')
    peer['host'] = str(ipaddress.ip_address(peer['host']))
    if peer['host'] == peer['address']:
        raise ValueError('Peer SSH management must be separate from the data address')
    for key in ('identity', 'known_hosts'):
        path = Path(peer[key])
        if not path.is_absolute() or not path.is_file():
            raise ValueError('Peer SSH ' + key + ' must be an existing absolute file')
        peer[key] = str(path)
    if kind == 'usb':
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', row.get('usb_serial', '')):
            raise ValueError('USB topology requires the intended DUT USB serial')
    elif kind == 'ap':
        if row.get('band') not in ('2ghz', '5ghz', '6ghz') or not isinstance(row.get('ssid'), str) or not row['ssid']:
            raise ValueError('AP topology requires expected SSID and band')
        for section in (row, peer):
            if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', section.get('wifi_interface', '')):
                raise ValueError('AP topology requires both physical Wi-Fi interfaces')
    else:
        raise ValueError('Unknown product link')
    return row


def frequency_band(frequency):
    if frequency < 3000:
        return '2ghz'
    return '5ghz' if frequency < 5925 else '6ghz'


# Sizes of the DUT helper (agents/linux/network_link.py); a self-test keeps them equal.
PAYLOAD = 10 * 1024 * 1024
STATION_CHUNKS = 214
STATION_BATCH = 12
STATION_BYTES = (STATION_CHUNKS * 48 * 1024, STATION_CHUNKS * 16 * 1024 + PAYLOAD)
STATION_SECONDS = 480
TCP_SECONDS = 160


AP_SERVICES = ('router-lan-bridge', 'router-ap-5g', 'router-ap-2g')
AP_STATE = r'''
for unit in %s; do printf 'service %%s %%s\n' "$unit" "$(systemctl is-active "$unit" 2>/dev/null)"; done
nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device | sed 's/^/device /'
ip -4 -br addr show br-lan 2>/dev/null | sed 's/^/bridge /'
iw reg get 2>/dev/null | sed -n 's/^country \([A-Z0-9]*\):.*/country \1/p' | head -n 1
iw dev | awk '$1=="Interface"{name=$2} $1=="ssid"{$1="";ssid[name]=substr($0,2)} $1=="type"{type[name]=$2}
  $1=="addr"{addr[name]=$2} $1=="channel"{chan[name]=$2; freq[name]=substr($3,2)}
  END{for (n in type) printf "radio %%s %%s %%s %%s %%s %%s\n", n, type[n], addr[n], chan[n]+0, freq[n]+0, ssid[n]}'
''' % ' '.join(AP_SERVICES)


AP_COUNTRY = r'''
iw reg set "$1" || exit 1
i=0
while [ "$i" -lt 20 ]; do
  now=$(iw reg get | sed -n 's/^country \([A-Z0-9]*\):.*/\1/p' | head -n 1)
  [ "$now" = "$1" ] && break
  i=$((i+1)); sleep 0.5
done
printf 'country %s\n' "$now"
'''
AP_START_LOG = r'''
echo '== units'; journalctl -b --no-pager -o short-monotonic -n 300 \
    -u router-ap-5g -u router-ap-2g -u NetworkManager -u wpa_supplicant
echo '== kernel'; dmesg | grep -iE 'cfg80211|80211|wlan|wlx|rtw|rtl8|mt76|mt79|ath[0-9]|brcm|regulatory' | tail -n 80
echo '== regulatory'; iw reg get
echo '== rfkill'; rfkill list 2>/dev/null
echo '== wifi'; nmcli -f GENERAL,WIFI-PROPERTIES device show 2>/dev/null | grep -A40 -i 'TYPE:.*wifi$' | head -n 60
echo '== channels'; iw list 2>/dev/null | grep -E 'Band|MHz \[' | head -n 80
'''


AP_PASSPHRASE = r'''
connection=$(nmcli -g GENERAL.CONNECTION device show "$1") || exit 1
[ -n "$connection" ] || exit 1
printf 'psk %s\n' "$(nmcli -s -g 802-11-wireless-security.psk connection show "$connection")"
'''


class AccessPoint(Component):
    """The access point a booted Router profile brings up on its own."""

    @step('Set the regulatory country to {code}')
    def set_country(self, code):
        """Tell the kernel where the radio is, as a user of the product would.

        Without a country the kernel forbids starting a transmission on 5 GHz. The hint
        outlives a profile handover, so it is set before the Router clone boots.
        """
        if not re.fullmatch(r'[A-Z]{2}|00', code):
            raise ValueError('Invalid regulatory country')
        output = self.context.shell.run(['sudo', '-n', 'sh', '-c', AP_COUNTRY, 'sh', code],
                                        'router-ap-country', timeout=30, check=False).stdout
        rows = [line[8:].strip() for line in output.decode(errors='replace').splitlines()
                if line.startswith('country ')]
        if not rows or rows[-1] != code:
            raise Failure('The kernel did not accept regulatory country ' + code)

    @step('Stop the 5 GHz access point and start the 2.4 GHz one of the profile')
    def serve_2ghz(self):
        """The single radio serves one band, and the profile prefers 5 GHz."""
        run = self.context.shell.run
        run(['sudo', '-n', 'systemctl', 'stop', 'router-ap-5g.service'], 'router-ap-stop-5g', timeout=60, check=False)
        run(['sudo', '-n', 'systemctl', 'reset-failed', 'router-ap-5g.service', 'router-ap-2g.service'],
            'router-ap-reset-failed', timeout=15, check=False)
        # started() judges the outcome and attaches the start log.
        run(['sudo', '-n', 'systemctl', 'start', 'router-ap-2g.service'], 'router-ap-start-2g', timeout=90, check=False)

    @step('Wait for the Router profile to start its access point, at most {timeout} s')
    def started(self, band=None, timeout=90):
        """The radio in AP mode with its services, bridge and regulatory country.

        The profile starts 5 GHz after a bounded wait for the USB radio and falls back
        to 2.4 GHz, so the state is polled until it settles. ``band`` names the band
        the access point must be serving.
        """
        deadline = time.monotonic() + timeout
        while True:
            state = self._read()
            served = [row for row in state['access_points'] if band in (None, row['band'])]
            if served or time.monotonic() >= deadline:
                break
            time.sleep(3)
        self.attach('Router access point state', state)
        if not served:
            self._attach_start_log()
            raise Failure('The Router profile started no ' + (band + ' ' if band else '') + 'access point; services: '
                          + json.dumps(state['services']))
        return state

    @step('Clear the failed state of an access point unit the profile fell back from')
    def clear_fallback(self):
        """A soft reboot carries failed units into the next profile, where they do not exist.

        Falling back from 5 GHz to 2.4 GHz leaves the 5 GHz unit failed by design, and
        left alone that state would mark the original profile degraded after the return.
        """
        self.context.shell.run(['sudo', '-n', 'systemctl', 'reset-failed', 'router-ap-5g.service', 'router-ap-2g.service'],
                               'router-ap-reset-failed', timeout=15, check=False)

    @step('Read the passphrase the profile configured for the access point on {interface}')
    def passphrase(self, interface):
        """The key of the connection active on the radio, kept out of logs and attachments.

        It is the default the product ships, so it is not registered for masking:
        the default is an ordinary word and the report would lose it everywhere.
        """
        # The reply goes to a private file: a command log is written before the key
        # can be registered as a secret.
        with tempfile.TemporaryDirectory() as private:
            reply = Path(private) / 'reply'
            self.context.shell.download(['sudo', '-n', 'sh', '-c', AP_PASSPHRASE, 'sh', interface],
                                        reply, 'router-ap-passphrase', timeout=15)
            output = reply.read_bytes()
        # The login shell prints its banner first, so the key is the marked line.
        rows = [line[4:] for line in output.decode(errors='replace').splitlines() if line.startswith('psk ')]
        value = rows[-1].rstrip('\r') if rows else ''
        if not 8 <= len(value) <= 63:
            raise Failure('The access point connection on ' + interface + ' has no WPA passphrase')
        return value

    def _attach_start_log(self):
        """What the profile, NetworkManager, the supplicant and the kernel said about the radio."""
        output = self.context.shell.run(['sudo', '-n', 'sh', '-c', AP_START_LOG], 'router-ap-start-log',
                                        timeout=30, check=False).stdout
        if self.reporting is not None:
            self.reporting.attach_text('Router access point start log', output.decode(errors='replace')[-60000:])

    def _read(self):
        output = self.context.shell.run(['sudo', '-n', 'sh', '-c', AP_STATE], 'router-ap-state', timeout=30).stdout
        state = {'services': {}, 'devices': [], 'bridge': [], 'country': None, 'access_points': [], 'radios': []}
        for line in output.decode(errors='replace').splitlines():
            kind, _, rest = line.partition(' ')
            if kind == 'service':
                name, _, active = rest.partition(' ')
                state['services'][name] = active
            elif kind == 'device':
                state['devices'].append(rest)
            elif kind == 'bridge':
                state['bridge'].append(' '.join(rest.split()))
            elif kind == 'country':
                state['country'] = rest
            elif kind == 'radio':
                name, mode, address, channel, frequency, *ssid = rest.split(' ')
                radio = {'interface': name, 'type': mode, 'bssid': address, 'channel': int(channel),
                         'frequency': int(frequency), 'ssid': ' '.join(ssid)}
                state['radios'].append(radio)
                if mode == 'AP' and radio['frequency']:
                    state['access_points'].append({**radio, 'band': frequency_band(radio['frequency'])})
        return state


class NetworkLinks(Component):
    def __init__(self, context, topology, *, router=None):
        super().__init__(context)
        self.topology = topology
        self.router = router

    @step('Run the link helper on the reserved network peer in {mode} mode')
    def peer(self, mode, request, label):
        settings = self.topology['peer']
        source = (AGENTS_ROOT / 'network_link.py').read_text()
        command = shlex.join(['sudo', '-n', 'python3', '-c', source, mode, json.dumps(request)])
        argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'UserKnownHostsFile=' + settings['known_hosts'], '-o', 'ConnectTimeout=5',
                '-o', 'ServerAliveInterval=3', '-o', 'ServerAliveCountMax=2',
                '-i', settings['identity'], settings['user'] + '@' + settings['host'], command]
        try:
            response = self.context.commands.run(argv, label, timeout=TCP_SECONDS, check=False)
        except ConnectionLost as error:
            # Exit 255 here is the reserved peer's SSH, not the DUT transport:
            # it must not invalidate DUT readiness for the following cases.
            raise Failure('Reserved network peer SSH connection failed (exit 255)') from error
        result = json_reply(response.stdout, label)
        if response.returncode or result.get('status') == 'failed':
            raise Failure('Network peer helper failed: ' + str(result.get('error', 'exit ' + str(response.returncode))))
        return result

    @step('Read the DUT access point identity and associate the MikroTik station with it')
    def associate_station(self, script, request):
        row = self.topology
        ap = json_reply(self.context.shell.run(['sudo', '-n', 'python3', script, 'ap-identity',
                                                json.dumps(request)], 'network-link-ap-identity').stdout,
                        'network-link-ap-identity')
        if frequency_band(ap['frequency']) != row['band']:
            raise Failure('DUT AP is operating in another frequency band')
        settings = row['peer']
        name = settings.get('psk_env')
        if name and not os.environ.get(name):
            raise Failure('MikroTik AP passphrase environment variable is missing')
        from_dut = settings.get('psk_source') == 'dut'
        if from_dut:
            passphrase = AccessPoint(self.context).passphrase(row['wifi_interface'])
        else:
            passphrase = os.environ[name] if name else ''
        station = self.router.connect_station(row['ssid'], band=row['band'], bssid=ap['bssid'],
                                              dhcp_server=row['address'],
                                              security=settings.get('security', 'wpa2'),
                                              passphrase=passphrase, masked=not from_dut)
        peer_address = ipaddress.IPv4Interface(station['address'])
        if peer_address.network != ipaddress.IPv4Network(row['subnet']) or str(peer_address.ip) == row['address']:
            raise Failure('MikroTik DHCP address does not match the DUT AP subnet')
        return station, str(peer_address.ip)

    @step('Exchange at least 10 MiB in each direction through the leased MikroTik station')
    def station_traffic(self, port, token, peer):
        """Verified upload chunks in bounded router calls, then one counted download stream.

        RouterOS fetch needs about a second per request and refuses a 64 KiB body, so
        the upload is many small requests; the download is a single 10 MiB stream.
        """
        uploaded = downloaded = 0
        started = time.monotonic()

        def same_station(part):
            if part.get('status') != 'passed' or part.get('nonce') != token:
                raise Failure('MikroTik station did not confirm its transfer')
            if any(part.get(key) != peer.get(key) for key in ('bssid', 'dhcp_server', 'address')):
                raise Failure('MikroTik station changed association or lease during transfer')

        for batch, first in enumerate(range(0, STATION_CHUNKS, STATION_BATCH)):
            part = self.router.station_exchange(port=port, nonce=token, first=first,
                                                count=min(STATION_BATCH, STATION_CHUNKS - first))
            same_station(part)
            uploaded += part['upload_bytes']
            downloaded += part['download_bytes']
            if batch % 4 == 3:
                self.router.renew()
        chunks_seconds = time.monotonic() - started
        part = self.router.station_download(port=port, nonce=token, kib=PAYLOAD // 1024)
        same_station(part)
        downloaded += part['download_bytes']
        return {'status': 'passed', 'nonce': token, 'upload_bytes': uploaded, 'download_bytes': downloaded,
                'bssid': part['bssid'], 'dhcp_server': part['dhcp_server'], 'address': part['address'],
                'chunk_seconds': round(chunks_seconds, 1),
                'stream_seconds': round(time.monotonic() - started - chunks_seconds, 1)}

    @step('Verify fresh physical link identity and exchange finite payloads in both directions')
    def verify(self, kind):
        ctx, row = self.context, self.topology
        if ctx.network and ctx.network.get('address') == row['address']:
            raise Failure('Use a separate DUT management path for network-link checks')
        token = uuid.uuid4().hex
        def endpoint(role, local):
            request = {'kind': kind, 'role': role, 'nonce': token,
                       'interface': local['interface'], 'address': local['address']}
            if kind == 'usb':
                request['usb_serial'] = row['usb_serial']
            else:
                request['wifi_interface'] = local['wifi_interface']
                request['ssid'] = row['ssid']
            return request
        dut_request = endpoint('dut', row)
        script = ctx.remote + '/network-link-' + token + '.py'
        result_path = ctx.remote + '/network-link-' + token + '.jsonl'
        try:
            with self.step('Upload the link helper to the DUT'):
                ctx.shell.upload(script, (AGENTS_ROOT / 'network_link.py').read_bytes(), 'network-link-upload-' + token)
            if self.router:
                self.router.require_station_fetch()
                peer, dut_request['remote_address'] = self.associate_station(script, dut_request)
            else:
                dut_request['remote_address'] = row['peer']['address']
                peer_request = endpoint('peer', row['peer'])
                peer_request['remote_address'] = row['address']
            with self.step('Read the current link identity on the DUT'):
                label = 'network-link-dut-' + token
                dut = json_reply(ctx.shell.run(['sudo', '-n', 'python3', script, 'observe',
                                                json.dumps(dut_request)], label).stdout, label)
            if not self.router:
                peer = self.peer('observe', peer_request, 'network-link-peer-' + token)
            observations = [dut, peer]
            self.attach('Current physical product link', {'kind': kind, 'dut': dut, 'peer': peer})
            if kind == 'ap':
                with self.step('Verify the peer uses the DUT access point on the expected band'):
                    if dut['bssid'] != peer['bssid']:
                        raise Failure('Peer is associated with another AP')
                    if not self.router and frequency_band(peer['frequency']) != row['band']:
                        raise Failure('AP is operating on another frequency band')
            server_mode = 'http-server' if self.router else 'server'
            command = shlex.join(['sudo', '-n', 'python3', script, server_mode, json.dumps(dut_request)])
            command += ' > ' + shlex.quote(result_path)
            with ExitStack() as stack:
                with self.step('Start a finite TCP listener on the DUT and wait until it accepts connections'):
                    process = stack.enter_context(
                        ctx.shell.background(['sh', '-c', command], 'network-link-server-' + token,
                                             timeout=STATION_SECONDS if self.router else TCP_SECONDS))
                    deadline = time.monotonic() + 8
                    label = 'network-link-listener-' + token
                    while True:
                        output = ctx.shell.run(['cat', result_path], label, check=False).stdout
                        try:
                            status = json_reply(output, label)
                        except Failure:
                            status = {}
                        if status.get('status') == 'listening':
                            break
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise Failure('DUT finite TCP listener did not become ready')
                        time.sleep(0.2)
                expected = ('upload_bytes', 'download_bytes', 'nonce')
                if self.router:
                    client = self.station_traffic(status['port'], token, peer)
                else:
                    client = self.peer('client', {**peer_request, 'port': status['port']},
                                       'network-link-transfer-' + token)
                    expected += ('upload_sha256', 'download_sha256')
                with self.step('Read the listener result on the DUT'):
                    process.wait(timeout=8)
                    label = 'network-link-result-' + token
                    server = json_reply(ctx.shell.run(['cat', result_path], label).stdout, label)
                upload, download = STATION_BYTES if self.router else (PAYLOAD, PAYLOAD)
                with self.step('Verify both endpoints confirm the same complete exchange of at least 10 MiB in each direction'):
                    if (client.get('status') != 'passed' or server.get('status') != 'passed'
                            or any(client.get(key) != server.get(key) for key in expected)
                            or client.get('nonce') != token or client.get('upload_bytes') != upload
                            or client.get('download_bytes') != download):
                        raise Failure('Both endpoints did not confirm the same complete fresh TCP exchange')
                    self.attach('Finite TCP payload verification', {'client': client, 'server': server})
            return {'observations': observations, 'client': client, 'server': server}
        finally:
            # Delete only this case's nonce-owned files; no peer files are made.
            with self.step('Remove the link helper and its result from the DUT'):
                ctx.shell.run(['rm', '-f', script, result_path], 'network-link-cleanup-' + token,
                              timeout=10)
