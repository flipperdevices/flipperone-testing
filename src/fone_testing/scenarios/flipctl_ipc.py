#!/usr/bin/env python3
"""Ping the running FlipCTL service over its desktop IPC socket (stdlib only)."""
from pathlib import Path
import socket
import sys

import _panel


def ipc_ping():
    with _panel.step('Send ping to the FlipCTL desktop IPC socket and read the reply'):
        uid, _, env = _panel.service_environment()
        path = str(Path(env.get('XDG_RUNTIME_DIR', '/run/user/' + str(uid))) / 'flipctl.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(path)
            client.sendall(b'ping\n')
            answer = client.recv(256).decode().strip()
    with _panel.step('Read the flipctl.service activity state'):
        active = _panel.command('systemctl', 'is-active', 'flipctl.service')
    return {'reply': answer, 'service_active': active}


def scenario(request):
    return ipc_ping()


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ()))
