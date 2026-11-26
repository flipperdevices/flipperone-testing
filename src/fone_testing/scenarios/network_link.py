#!/usr/bin/env python3
"""Read-only link observations and bounded interface-bound finite TCP exchange."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
from pathlib import Path
import re
import socket
import signal
import subprocess
import sys

SIZE = 256 * 1024
HTTP_CHUNK = 16 * 1024


def command(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=8)
    if result.returncode:
        raise RuntimeError(argv[0] + ' observation failed')
    return result.stdout.strip()


def address(value):
    return str(ipaddress.IPv4Address(value))


def interface(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', value):
        raise ValueError('Invalid network interface')
    return value


def read_text(path):
    return Path(path).read_text().strip()


def ap_identity(request):
    name = interface(request['interface'])
    wifi = interface(request['wifi_interface'])
    info = command(['iw', 'dev', wifi, 'info'])
    if not re.search(r'^\s*type AP\s*$', info, re.M):
        raise RuntimeError('DUT radio is not in AP mode')
    mac = re.search(r'^\s*addr ([0-9a-f:]{17})\s*$', info, re.M | re.I)
    channel = re.search(r'^\s*channel (\d+) \((\d+) MHz\)', info, re.M)
    ssid = re.search(r'^\s*ssid (.*)$', info, re.M)
    if mac is None or channel is None:
        raise RuntimeError('Could not read DUT AP BSSID/channel')
    if ssid is None or ssid[1] != request['ssid']:
        raise RuntimeError('DUT AP advertises another SSID')
    if wifi != name and Path('/sys/class/net/' + wifi + '/master').resolve(strict=True).name != name:
        raise RuntimeError('DUT AP is not attached to the data bridge')
    return {'bssid': mac[1].lower(), 'channel': int(channel[1]),
            'frequency': int(channel[2]), 'ssid': ssid[1]}


def observe(request):
    name = interface(request['interface'])
    local, remote = address(request['address']), address(request['remote_address'])
    rows = json.loads(command(['ip', '-j', '-4', 'addr', 'show', 'dev', name]))
    addresses = [item['local'] for row in rows for item in row.get('addr_info', [])]
    if local not in addresses:
        raise RuntimeError('Configured data address is absent from expected interface')
    routes = json.loads(command(['ip', '-j', '-4', 'route', 'get', remote, 'from', local]))
    if len(routes) != 1 or routes[0].get('dev') != name:
        raise RuntimeError('Data route uses another interface')
    result = {'interface': name, 'address': local, 'route_device': routes[0]['dev'],
              'carrier': read_text('/sys/class/net/' + name + '/carrier')}
    if result['carrier'] != '1':
        raise RuntimeError('Data link has no carrier')
    kind, role = request['kind'], request['role']
    if kind == 'usb' and role == 'peer':
        device = Path('/sys/class/net/' + name + '/device').resolve(strict=True)
        usb = next((parent for parent in (device, *device.parents)
                    if (parent / 'idVendor').is_file() and (parent / 'idProduct').is_file()), None)
        if usb is None or read_text(usb / 'idVendor').lower() != '37c1':
            raise RuntimeError('Peer interface is not attached to a Flipper One USB device')
        driver = (device / 'driver').resolve(strict=True).name
        if driver != 'cdc_ncm':
            raise RuntimeError('USB peer is not using the NCM driver')
        result.update(driver=driver, usb_serial=read_text(usb / 'serial'))
        if result['usb_serial'] != request['usb_serial']:
            raise RuntimeError('USB peer is attached to another DUT')
    elif kind == 'usb':
        if name != 'flipusb0':
            raise RuntimeError('Expected the shipped flipusb0 gadget interface')
        gadgets = []
        for gadget in Path('/sys/kernel/config/usb_gadget').glob('*'):
            if not (gadget / 'UDC').is_file() or not read_text(gadget / 'UDC'):
                continue
            if read_text(gadget / 'idVendor').lower() != '0x37c1':
                continue
            functions = [function for function in (gadget / 'functions').glob('ncm.*')
                         if (function / 'ifname').is_file() and read_text(function / 'ifname') == name]
            if functions:
                gadgets.append(gadget)
        if len(gadgets) != 1:
            raise RuntimeError('No unique bound Flipper One NCM gadget owns flipusb0')
        serials = [read_text(path) for path in (gadgets[0] / 'strings').glob('*/serialnumber')]
        if not serials or set(serials) != {request['usb_serial']}:
            raise RuntimeError('DUT gadget USB serial does not match the configured DUT')
        result.update(usb_serial=request['usb_serial'])
    elif kind == 'ap':
        wifi = interface(request['wifi_interface'])
        if role == 'dut':
            result.update(ap_identity(request))
        else:
            if wifi != name:
                raise RuntimeError('Peer data interface must be the associated Wi-Fi radio')
            command(['iw', 'dev', wifi, 'info'])
            link = command(['iw', 'dev', wifi, 'link'])
            connected = re.search(r'^Connected to ([0-9a-f:]{17})\b', link, re.M | re.I)
            frequency = re.search(r'^\s*freq: (\d+)\s*$', link, re.M)
            if connected is None or frequency is None:
                raise RuntimeError('External peer is not associated with an AP')
            result.update(bssid=connected[1].lower(), frequency=int(frequency[1]))
            uuid = command(['nmcli', '-g', 'GENERAL.CON-UUID', 'device', 'show', wifi])
            method = command(['nmcli', '-g', 'ipv4.method', 'connection', 'show', uuid])
            options = command(['nmcli', '-g', 'DHCP4.OPTION', 'device', 'show', wifi])
            # `nmcli -g` joins a multi-valued field into one line with " | ".
            servers = [value.strip() for name, separator, value in
                       (item.partition('=') for item in re.split(r'\s*[|\n]\s*', options))
                       if separator and name.strip() == 'dhcp_server_identifier']
            result['dhcp_auto'] = method == 'auto' and servers == [remote]
            if not result['dhcp_auto']:
                raise RuntimeError('External peer has no active automatic IPv4 DHCP lease')
    else:
        raise ValueError('Unknown link kind')
    return result


def payload(nonce, direction):
    seed = hashlib.sha256((nonce + direction).encode()).digest()
    return seed * (SIZE // len(seed))


def receive(stream, count):
    chunks, length = [], 0
    while length < count:
        value = stream.recv(min(count - length, 16384))
        if not value:
            raise RuntimeError('Truncated finite TCP payload')
        chunks.append(value)
        length += len(value)
    return b''.join(chunks)


def bind_interface(stream, name):
    stream.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface(name).encode() + b'\0')


def bind_socket(stream, name, local):
    bind_interface(stream, name)
    stream.bind((address(local), 0))
    stream.settimeout(5)


def serve(request):
    nonce = request['nonce']
    with socket.socket() as listener:
        bind_socket(listener, request['interface'], request['address'])
        listener.listen(1)
        listener.settimeout(15)
        port = listener.getsockname()[1]
        # An event, never an envelope: the host reads it for readiness only.
        print(json.dumps({'event': 'ready', 'port': port}), flush=True)
        with listener.accept()[0] as stream:
            stream.settimeout(5)
            if stream.getpeername()[0] != address(request['remote_address']):
                raise RuntimeError('TCP sender is not the configured peer')
            received = receive(stream, SIZE)
            if received != payload(nonce, 'up'):
                raise RuntimeError('TCP upload payload mismatch')
            stream.sendall(payload(nonce, 'down'))
            acknowledgement = receive(stream, 64).decode('ascii')
            if acknowledgement != hashlib.sha256(payload(nonce, 'down')).hexdigest():
                raise RuntimeError('TCP download acknowledgement mismatch')
            return {'upload_bytes': len(received), 'download_bytes': SIZE,
                    'upload_sha256': hashlib.sha256(received).hexdigest(),
                    'download_sha256': acknowledgement, 'nonce': nonce}


def exchange(request):
    with socket.socket() as stream:
        bind_socket(stream, request['interface'], request['address'])
        stream.connect((address(request['remote_address']), int(request['port'])))
        sent = payload(request['nonce'], 'up')
        stream.sendall(sent)
        received = receive(stream, SIZE)
        if received != payload(request['nonce'], 'down'):
            raise RuntimeError('TCP download payload mismatch')
        digest = hashlib.sha256(received).hexdigest()
        stream.sendall(digest.encode('ascii'))
        return {'upload_bytes': len(sent), 'download_bytes': len(received),
                'upload_sha256': hashlib.sha256(sent).hexdigest(),
                'download_sha256': digest, 'nonce': request['nonce']}


def serve_http(request):
    """RouterOS fetch transports each bounded chunk over its station VRF."""
    nonce = request['nonce']
    remote = address(request['remote_address'])
    upload_hash, download_hash = hashlib.sha256(), hashlib.sha256()
    index = 0

    def chunk(direction):
        seed = f'{nonce}{direction}{index}:'.encode()
        return (seed * 512)[:HTTP_CHUNK]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            nonlocal index
            if (self.client_address[0] != remote or self.path != f'/{nonce}/{index}'
                    or self.headers.get_all('Content-Length') != [str(HTTP_CHUNK)]
                    or self.headers.get('Transfer-Encoding')):
                self.send_error(400)
                return
            self.connection.settimeout(2)
            body = self.rfile.read(HTTP_CHUNK)
            if body != chunk('u'):
                self.send_error(422)
                return
            reply = chunk('d')
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)
            upload_hash.update(body)
            download_hash.update(reply)
            index += 1

    with HTTPServer((address(request['address']), 0), Handler, bind_and_activate=False) as server:
        bind_interface(server.socket, request['interface'])
        server.server_bind()
        server.server_activate()
        server.timeout = 4
        print(json.dumps({'event': 'ready', 'port': server.server_port}), flush=True)
        while index < SIZE // HTTP_CHUNK:
            previous = index
            server.handle_request()
            if previous == index:
                raise RuntimeError('Missing or invalid station HTTP chunk')
    return {'nonce': nonce, 'upload_bytes': SIZE, 'download_bytes': SIZE,
            'upload_sha256': upload_hash.hexdigest(), 'download_sha256': download_hash.hexdigest()}


def main():
    # A lost SSH controller cannot leave an indefinitely live server.
    signal.alarm(35)
    modes = {'observe': observe, 'server': serve, 'client': exchange, 'http-server': serve_http,
             'ap-identity': ap_identity}
    # The reply envelope the DUT's runner reads. The reserved network peer is sent this file as
    # source with its request in argv, but the lab peer answers with its own helper's flat
    # object; an envelope printed here on a peer is harmless and the host does not rely on it.
    reply = {'status': 'failed', 'value': None, 'error': None, 'diagnostics': {}, 'steps': []}
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in modes:
        reply.update(error='Unexpected network link arguments', error_code='refused')
        code = 2
    else:
        try:
            request = json.loads(sys.argv[2]) if len(sys.argv) > 2 else json.load(sys.stdin)
            if not re.fullmatch(r'[a-f0-9]{32}', request.get('nonce', '')):
                raise ValueError('Invalid scenario nonce')
            reply.update(status='passed', value=modes[sys.argv[1]](request))
            code = 0
        except Exception as error:
            reply['error'] = type(error).__name__ + ': ' + str(error)
            code = 1
    print(json.dumps(reply), flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
