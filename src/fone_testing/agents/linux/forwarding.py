#!/usr/bin/env python3
"""Bounded data endpoints and observation only; never changes DUT routing.

Invoked over an explicitly configured endpoint SSH connection. Each process
has a 30-second absolute deadline and bounded payload/memory. No persistent
servers, profile changes, firewall changes or packet payload artifacts.
"""
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import sys
import time

MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 30


def emit(value):
    print(json.dumps(value), flush=True)


def receive(sock, size, deadline):
    body = bytearray()
    while len(body) < size:
        sock.settimeout(max(.001, deadline - time.monotonic()))
        part = sock.recv(min(65536, size - len(body)))
        if not part:
            raise RuntimeError('Truncated transfer')
        body.extend(part)
    return bytes(body)


def peer(request):
    size = request['size']
    if type(size) is not int or not 1 <= size <= MAX_BYTES:
        raise ValueError('Invalid functional transfer size')
    address = str(ipaddress.IPv4Address(request['address']))
    if not 1 <= request['port'] <= 65535 and request['role'] != 'server':
        raise ValueError('Invalid transfer port')
    token = bytes.fromhex(request['nonce'])
    if len(token) != 32:
        raise ValueError('Invalid transfer nonce')
    deadline = time.monotonic() + TIMEOUT
    if request['role'] == 'server':
        with socket.socket() as listener:
            listener.settimeout(TIMEOUT)
            listener.bind((address, request['port']))
            listener.listen(1)
            emit({'ready': True, 'port': listener.getsockname()[1]})
            conn, _ = listener.accept()
            with conn:
                if receive(conn, 32, deadline) != token:
                    raise RuntimeError('Unexpected transfer peer')
                digest = hashlib.sha256()
                remaining = size
                while remaining:
                    chunk = receive(conn, min(65536, remaining), deadline)
                    digest.update(chunk)
                    remaining -= len(chunk)
                conn.settimeout(max(.001, deadline-time.monotonic()))
                if conn.recv(1):
                    raise RuntimeError('Transfer exceeds the requested byte count')
                emit({'bytes': size, 'sha256': digest.hexdigest()})
    elif request['role'] == 'client':
        with socket.socket() as conn:
            conn.settimeout(TIMEOUT)
            conn.bind((address, 0))
            conn.connect((str(ipaddress.IPv4Address(request['destination'])), request['port']))
            conn.sendall(token)
            digest = hashlib.sha256()
            remaining, counter = size, 0
            while remaining:
                chunk = hashlib.shake_256(token + counter.to_bytes(4, 'big')).digest(min(65536, remaining))
                conn.settimeout(max(.001, deadline-time.monotonic()))
                conn.sendall(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
                counter += 1
            conn.shutdown(socket.SHUT_WR)
            emit({'bytes': size, 'sha256': digest.hexdigest()})
    else:
        raise ValueError('Invalid endpoint role')


def segment(packet, source, destination, port):
    if len(packet) < 34:
        return None
    ether_type = int.from_bytes(packet[12:14], 'big')
    offset = 14
    if ether_type == 0x8100 and len(packet) >= 38:
        ether_type, offset = int.from_bytes(packet[16:18], 'big'), 18
    if ether_type != 0x0800 or len(packet) < offset + 20:
        return None
    ip = packet[offset:]
    header = (ip[0] & 15) * 4
    if ip[0] >> 4 != 4 or ip[9] != 6 or header < 20 or len(ip) < header + 20:
        return None
    if ip[12:16] != source or ip[16:20] != destination:
        return None
    # Fragments do not carry independent TCP headers.
    if int.from_bytes(ip[6:8], 'big') & 0x3fff:
        return None
    tcp = ip[header:]
    if int.from_bytes(tcp[2:4], 'big') != port:
        return None
    tcp_header = (tcp[12] >> 4) * 4
    total = int.from_bytes(ip[2:4], 'big')
    if tcp_header < 20 or total > len(ip) or total < header + tcp_header:
        return None
    return {'bytes': total - header - tcp_header, 'seq': int.from_bytes(tcp[4:8], 'big'),
            'source_port': int.from_bytes(tcp[:2], 'big'), 'syn': bool(tcp[13] & 2)}


def flow(packet, source, destination, port):
    value = segment(packet, source, destination, port)
    return value['bytes'] if value else 0


class Coverage:
    """Unique TCP stream bytes; retransmissions cannot manufacture full coverage."""
    def __init__(self):
        self.start = self.port = None
        self.intervals = []

    def add(self, value):
        if value['syn'] and self.start is None:
            self.start = (value['seq'] + 1) % 2**32
            self.port = value['source_port']
        if self.start is None or value['source_port'] != self.port or not value['bytes']:
            return
        start = (value['seq'] - self.start) % 2**32
        end = start + value['bytes']
        if end > MAX_BYTES + 32:
            return
        intervals = sorted([*self.intervals, (start, end)])
        merged = []
        for first, last in intervals:
            if merged and first <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], last))
            else:
                merged.append((first, last))
        if len(merged) > 8192:
            raise RuntimeError('TCP flow observation is too fragmented')
        self.intervals = merged

    @property
    def contiguous(self):
        return self.intervals[0][1] if self.intervals and self.intervals[0][0] == 0 else 0


def observe(request):
    interfaces = request['interfaces']
    if len(interfaces) != 2 or len(set(interfaces)) != 2:
        raise ValueError('Expected two distinct DUT interfaces')
    wifi = request['wifi']
    if wifi not in interfaces or not (Path('/sys/class/net') / wifi / 'phy80211').exists():
        raise ValueError('The requested DUT Wi-Fi interface is not wireless')
    wired = next(name for name in interfaces if name != wifi)
    if ((Path('/sys/class/net') / wired / 'phy80211').exists()
            or not (Path('/sys/class/net') / wired / 'device').exists()):
        raise ValueError('The requested DUT Ethernet interface is not a physical wired device')
    if any((Path('/sys/class/net') / name / 'master').resolve().name != 'br-lan' for name in interfaces):
        raise ValueError('Both DUT data interfaces must belong to the Router LAN bridge')
    info = subprocess.check_output(['iw', 'dev', wifi, 'info'], timeout=5).decode()
    if not re.search(r'^\s*type AP\s*$', info, re.M):
        raise ValueError('LAN forwarding requires the DUT Wi-Fi access point')
    mac = re.search(r'^\s*addr ([0-9a-fA-F:]{17})\s*$', info, re.M)
    if mac is None:
        raise ValueError('The DUT AP did not report a BSSID')
    source = ipaddress.IPv4Address(request['source']).packed
    destination = ipaddress.IPv4Address(request['destination']).packed
    sockets, counts, coverage = [], {}, {}
    def statistics():
        # Linux UAPI: SOL_PACKET=263, PACKET_STATISTICS=6 (TPACKET_V1).
        return {name: dict(zip(('packets', 'observer_drops'), struct.unpack('II', sock.getsockopt(263, 6, 8))))
                for name, sock in zip(interfaces, sockets)}
    try:
        for interface in interfaces:
            sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
            sockets.append(sock)
            # Hold a complete bounded transfer even during a short Python stall.
            # This is per-socket memory, not a global network/sysctl modification.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, MAX_BYTES)
            if sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF) < MAX_BYTES:
                sock.setsockopt(socket.SOL_SOCKET, 33, MAX_BYTES)  # SO_RCVBUFFORCE, CAP_NET_ADMIN
            if sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF) < MAX_BYTES:
                raise RuntimeError('DUT cannot allocate the required bounded observation buffer')
            sock.bind((interface, 0))
            sock.setblocking(False)
            counts[interface] = {'ingress_payload_bytes': 0, 'egress_payload_bytes': 0}
            coverage[interface] = {key: Coverage() for key in counts[interface]}
        emit({'ready': True, 'bssid': mac.group(1).lower()})
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            ready, _, _ = select.select(sockets, [], [], min(.5, max(0, deadline-time.monotonic())))
            for sock in ready:
                packet, address = sock.recvfrom(65536 + 64)
                value = segment(packet, source, destination, request['port'])
                key = 'egress_payload_bytes' if address[2] == socket.PACKET_OUTGOING else 'ingress_payload_bytes'
                if value and address[0] in coverage:
                    stream = coverage[address[0]][key]
                    stream.add(value)
                    counts[address[0]][key] = stream.contiguous
            ingress, egress = interfaces
            if (counts[ingress]['ingress_payload_bytes'] >= request['size']
                    and counts[egress]['egress_payload_bytes'] >= request['size']):
                emit({'interfaces': counts, 'capture_statistics': statistics()})
                return
        stats = statistics()
        if any(value['observer_drops'] for value in stats.values()):
            raise RuntimeError('Observer dropped packets; full DUT flow could not be verified: ' + json.dumps(stats))
        raise RuntimeError('The complete test flow was not observed entering and leaving DUT')
    finally:
        for sock in sockets:
            sock.close()


def main():
    try:
        request = json.loads(sys.argv[1])
        if request['role'] == 'observe':
            observe(request)
        else:
            peer(request)
        return 0
    except Exception as error:
        emit({'error': type(error).__name__ + ': ' + str(error)})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
