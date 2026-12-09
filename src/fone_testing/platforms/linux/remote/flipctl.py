#!/usr/bin/env python3
"""Standalone Flipctl HTTP, stream and desktop IPC client (stdlib only).

The host SDK invokes this file over SSH. Atomic on-device test helpers import
the same client from an explicitly uploaded adjacent support module.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import socket
import struct
import subprocess
import sys
import time


def command(*argv, timeout=15):
    return subprocess.check_output(argv, timeout=timeout, stderr=subprocess.STDOUT).decode().strip()


class Flipctl:
    def __init__(self, port=8899):
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError('Invalid localhost panel port')
        self.port = port

    def request(self, path, body=None, *, json_response=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.port,
                                                timeout=90 if path == '/apps/install' else 12)
        try:
            connection.request('GET' if body is None else 'POST', path,
                               None if body is None else json.dumps(body),
                               {'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024 or response.status != 200:
                raise OSError(f'Unexpected HTTP response for {path}: {response.status}')
            return json.loads(data) if json_response else data.decode()
        finally:
            connection.close()

    def installed_apps(self):
        return self.request('/apps.json')['installed']

    def install_app(self, path):
        return self.request('/apps/install', {'path': path})

    def run_app(self, key):
        return self.request('/apps/run', {'key': key})

    def remove_app(self, key):
        return self.request('/apps/remove', {'key': key})

    def press_key(self, key):
        pending = None
        try:
            self.request('/input', {'key': key, 'down': True}, json_response=False)
        except BaseException as error:
            pending = error
            raise
        finally:
            try:
                self.request('/input', {'key': key, 'down': False}, json_response=False)
            except Exception as error:
                if pending is None:
                    raise
                pending.add_note('Key release failed: ' + str(error))

    def frame(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request('GET', '/stream')
            response = connection.getresponse()
            if response.status != 200:
                raise OSError('Panel stream did not return HTTP 200')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                header = response.read(8)
                if len(header) != 8:
                    raise ValueError('Truncated panel frame header')
                x, y, width, height = struct.unpack('<4H', header)
                if not width and not height:
                    continue
                if not width or not height or width * height > 2 * 1024 * 1024:
                    raise ValueError(f'Invalid or oversized panel frame: {(x,y,width,height)}')
                pixels = response.read(width * height)
                if len(pixels) != width * height:
                    raise ValueError('Truncated panel pixels')
                return {'x': x, 'y': y, 'width': width, 'height': height, 'bytes': len(pixels),
                        'sha256': hashlib.sha256(pixels).hexdigest(),
                        'distinct_greys': len(set(pixels))}
            raise TimeoutError('Panel sent only heartbeats, no rendered frame')
        finally:
            connection.close()

    def ping(self):
        uid, _, env = service_environment()
        path = str(Path(env.get('XDG_RUNTIME_DIR', '/run/user/' + str(uid))) / 'flipctl.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(path)
            client.sendall(b'ping\n')
            answer = client.recv(256).decode().strip()
        state = subprocess.run(['systemctl', 'is-active', 'flipctl.service'], capture_output=True,
                               text=True, timeout=15).stdout.strip()
        return {'reply': answer, 'service_active': state}



def service_environment():
    pid = int(command('systemctl', 'show', 'flipctl.service', '--property=MainPID', '--value'))
    if pid <= 0:
        raise RuntimeError('flipctl.service has no live main process')
    proc = Path('/proc') / str(pid)
    owner = proc.stat().st_uid
    env = {}
    for item in (proc / 'environ').read_bytes().split(b'\0'):
        name, separator, value = item.partition(b'=')
        if separator and name in (b'HOME', b'XDG_DATA_HOME', b'XDG_CACHE_HOME', b'XDG_RUNTIME_DIR', b'FLIPCTL_APPS_URL'):
            env[name.decode()] = value.decode()
    home = Path(env.get('HOME', pwd.getpwuid(owner).pw_dir))
    return owner, home, env


def main():
    try:
        request = json.load(sys.stdin)
        client = Flipctl(request.get('port', 8899))
        operation = request['operation']
        if operation == 'ping':
            value = client.ping()
        elif operation == 'frame':
            value = client.frame()
        elif operation == 'installed_apps':
            value = client.installed_apps()
        elif operation == 'install_app':
            value = client.install_app(request['path'])
        elif operation == 'run_app':
            value = client.run_app(request['key'])
        elif operation == 'remove_app':
            value = client.remove_app(request['key'])
        elif operation == 'press_key':
            value = client.press_key(request['key'])
        else:
            raise ValueError('Unknown Flipctl operation')
        print(json.dumps({'result': value}))
        return 0
    except Exception as error:
        print(json.dumps({'error': str(error), 'diagnostics': {'cleanup_errors': getattr(error, '__notes__', [])},
                          'error_type': 'protocol' if isinstance(error, (ValueError, KeyError)) else 'operation'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
