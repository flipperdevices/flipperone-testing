"""Finite traffic checks on existing product links with an independent peer."""
from __future__ import annotations

from contextlib import ExitStack
import ipaddress
import json
from pathlib import Path
import re
import shlex
import time
import uuid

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


def last_json(output):
    try:
        return json.loads(output.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Failure('Network helper returned no valid structured result') from None


class NetworkLinks(Component):
    def __init__(self, context, topology):
        super().__init__(context)
        self.topology = topology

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
            response = self.context.commands.run(argv, label, timeout=40, check=False)
        except ConnectionLost as error:
            # Exit 255 here is the reserved peer's SSH, not the DUT transport:
            # it must not invalidate DUT readiness for the following cases.
            raise Failure('Reserved network peer SSH connection failed (exit 255)') from error
        result = last_json(response.stdout)
        if response.returncode or result.get('status') == 'failed':
            raise Failure('Network peer helper failed: ' + str(result.get('error', 'exit ' + str(response.returncode))))
        return result

    @step('Verify fresh physical link identity and exchange finite payloads in both directions')
    def verify(self, kind):
        ctx, row = self.context, self.topology
        if ctx.network and ctx.network.get('address') == row['address']:
            raise Failure('Use a separate DUT management path for network-link checks')
        token = uuid.uuid4().hex
        requests = []
        for role, local, remote in (('dut', row, row['peer']), ('peer', row['peer'], row)):
            request = {'kind': kind, 'role': role, 'nonce': token,
                       'interface': local['interface'], 'address': local['address'],
                       'remote_address': remote['address']}
            if kind == 'usb':
                request['usb_serial'] = row['usb_serial']
            else:
                request['wifi_interface'] = local['wifi_interface']
                request['ssid'] = row['ssid']
            requests.append(request)
        script = ctx.remote + '/network-link-' + token + '.py'
        result_path = ctx.remote + '/network-link-' + token + '.jsonl'
        try:
            with self.step('Upload the link helper to the DUT'):
                ctx.shell.upload(script, (AGENTS_ROOT / 'network_link.py').read_bytes(), 'network-link-upload-' + token)
            with self.step('Read the current link identity on the DUT'):
                observed = last_json(ctx.shell.run(['sudo', '-n', 'python3', script, 'observe',
                                     json.dumps(requests[0])], 'network-link-dut-' + token).stdout)
            observations = [observed, self.peer('observe', requests[1], 'network-link-peer-' + token)]
            self.attach('Current physical product link', {'kind': kind, 'dut': observations[0], 'peer': observations[1]})
            if kind == 'ap':
                with self.step('Verify the peer uses the DUT access point on the expected band'):
                    dut, peer = observations
                    if dut['bssid'] != peer['bssid']:
                        raise Failure('Peer is associated with another AP')
                    band = '2ghz' if peer['frequency'] < 3000 else '5ghz' if peer['frequency'] < 5925 else '6ghz'
                    if band != row['band']:
                        raise Failure('AP is operating on another frequency band')
            command = shlex.join(['sudo', '-n', 'python3', script, 'server', json.dumps(requests[0])])
            command += ' > ' + shlex.quote(result_path)
            with ExitStack() as stack:
                with self.step('Start a finite TCP listener on the DUT and wait until it accepts connections'):
                    process = stack.enter_context(
                        ctx.shell.background(['sh', '-c', command], 'network-link-server-' + token, timeout=35))
                    deadline = time.monotonic() + 8
                    while True:
                        output = ctx.shell.run(['cat', result_path], 'network-link-listener-' + token,
                                               check=False).stdout
                        try:
                            status = last_json(output)
                        except Failure:
                            status = {}
                        if status.get('status') == 'listening':
                            break
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise Failure('DUT finite TCP listener did not become ready')
                        time.sleep(0.2)
                client = self.peer('client', {**requests[1], 'port': status['port']}, 'network-link-transfer-' + token)
                with self.step('Read the listener result on the DUT'):
                    process.wait(timeout=8)
                    server = last_json(ctx.shell.run(['cat', result_path], 'network-link-result-' + token).stdout)
                with self.step('Verify both endpoints confirm the same complete 256 KiB exchange in each direction'):
                    expected = ('upload_bytes', 'download_bytes', 'upload_sha256', 'download_sha256', 'nonce')
                    if (client.get('status') != 'passed' or server.get('status') != 'passed'
                            or any(client.get(key) != server.get(key) for key in expected)
                            or client.get('nonce') != token or client.get('upload_bytes') != 256 * 1024
                            or client.get('download_bytes') != 256 * 1024):
                        raise Failure('Both endpoints did not confirm the same complete fresh TCP exchange')
                    self.attach('Finite TCP payload verification', {'client': client, 'server': server})
            return {'observations': observations, 'client': client, 'server': server}
        finally:
            # Delete only this case's nonce-owned files; no peer files are made.
            with self.step('Remove the link helper and its result from the DUT'):
                ctx.shell.run(['rm', '-f', script, result_path], 'network-link-cleanup-' + token,
                              timeout=10)
