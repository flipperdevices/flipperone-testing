#!/usr/bin/env python3
"""The product scenarios' shared code: journal, panel client, FlipCTL service and reply (stdlib only).

Delivered beside every product scenario and never started itself. A scenario reaches it
only as ``_panel.<name>``, so there is one module object and one patch target.
"""
from contextlib import contextmanager
import hashlib
import http.client
import json
from pathlib import Path
import pwd
import signal
import struct
import subprocess
import sys
import time


# Actions of the running scenario, returned to the host as its report steps.
JOURNAL = []


@contextmanager
def step(title):
    """Record one action and its outcome; the scenario's control flow is unchanged."""
    row = {'title': title, 'status': 'passed'}
    JOURNAL.append(row)
    began = time.monotonic()
    try:
        yield
    except BaseException as error:
        row['status'] = 'failed'
        row['error'] = (type(error).__name__ + ': ' + str(error))[:300]
        raise
    finally:
        row['seconds'] = round(time.monotonic() - began, 3)


def command(*argv, timeout=15):
    return subprocess.check_output(argv, timeout=timeout, stderr=subprocess.STDOUT).decode().strip()


def finish_cleanup(pending, cleanup):
    """Run cleanup from ``finally`` without replacing the scenario's own failure.

    With no scenario failure a cleanup error is the verdict. Otherwise it is kept
    as diagnostics of the original exception, which continues to propagate.
    """
    try:
        cleanup()
    except Exception as error:
        if pending is None:
            raise
        pending.fone_diagnostics = {**(getattr(pending, 'fone_diagnostics', None) or {}),
                                    'cleanup_error': type(error).__name__ + ': ' + str(error)}


class Panel:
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
                raise RuntimeError(f'Unexpected HTTP response for {path}: {response.status}')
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
        try:
            self.request('/input', {'key': key, 'down': True}, json_response=False)
        finally:
            self.request('/input', {'key': key, 'down': False}, json_response=False)

    def frame(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request('GET', '/stream')
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError('Panel stream did not return HTTP 200')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                header = response.read(8)
                if len(header) != 8:
                    raise RuntimeError('Truncated panel frame header')
                x, y, width, height = struct.unpack('<4H', header)
                if not width and not height:
                    continue
                if (x, y, width, height) != (0, 0, 256, 144):
                    raise RuntimeError(f'Unexpected panel frame region: {(x,y,width,height)}')
                pixels = response.read(width * height)
                if len(pixels) != width * height:
                    raise RuntimeError('Truncated panel pixels')
                return {'width': width, 'height': height, 'bytes': len(pixels),
                        'sha256': hashlib.sha256(pixels).hexdigest(),
                        'distinct_greys': len(set(pixels))}
            raise RuntimeError('Panel sent only heartbeats, no rendered frame')
        finally:
            connection.close()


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


def app_inventory(rows):
    # Live app data/cache sizes may change without changing the installed apps.
    return sorted([{key: row.get(key) for key in ('key', 'name', 'runtime', 'location', 'shipped')}
                   for row in rows], key=lambda row: row['key'])


class Interrupted(RuntimeError):
    """The first SIGTERM; a RuntimeError, so the scenario's own except and finally blocks still clean up."""


class Refused(ValueError):
    """A start serve does not run: its argv or request is wrong, and nothing on the DUT has changed."""


def read_request(argv, keys):
    """The request on stdin for the argv ``['run']``: one JSON object whose keys are all in ``keys``."""
    if argv != ['run']:
        raise Refused('Expected the single argument run')
    try:
        request = json.load(sys.stdin)
    except ValueError:
        request = None
    if not isinstance(request, dict):
        raise Refused('The request is not one JSON object')
    unknown = sorted(set(request) - set(keys))
    if unknown:
        raise Refused('Unknown request keys: ' + ', '.join(unknown))
    return request


def serve(argv, body, keys):
    """Run ``body(request)`` and print its reply envelope as the last line; the exit code 0, 1 or 2.

    A refused start (exit 2) runs nothing. A failure (exit 1) carries the exception's
    ``fone_diagnostics``; its class's ``error_code`` only when the cleanup passed, since a
    failed cleanup is what the host has to see then.
    """
    JOURNAL.clear()
    stopping = []

    def terminate(signum, frame):
        # Only the first SIGTERM interrupts: a second one must not abort the cleanup the first started.
        if not stopping:
            stopping.append(signum)
            raise Interrupted('Application scenario interrupted; cleaning its owned resources')

    # Caught, never ignored: an ignored SIGTERM would survive exec into the cleanup's children.
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        reply = {'status': 'failed', 'value': None, 'error': None, 'diagnostics': {}, 'steps': JOURNAL}
        try:
            try:
                value = body(read_request(argv, keys))
            finally:
                # The scenario is over: no later signal may replace its reply.
                stopping.append('done')
            reply.update(status='passed', value=value)
            code = 0
        except Refused as error:
            reply.update(error=str(error), error_code='refused')
            code = 2
        except Exception as error:
            diagnostics = getattr(error, 'fone_diagnostics', None) or {}
            # The envelope needs a non-empty error text.
            reply.update(error=str(error) or type(error).__name__, diagnostics=diagnostics)
            if isinstance(error, Interrupted):
                reply['error_code'] = 'interrupted'
            elif getattr(type(error), 'error_code', None) and not diagnostics.get('cleanup_error'):
                reply['error_code'] = type(error).error_code
            code = 1
        # Flushed while the handler above still holds a late SIGTERM: the reply line is out before it is restored.
        print(json.dumps(reply), flush=True)
        return code
    finally:
        # In-process callers keep their own handler.
        signal.signal(signal.SIGTERM, previous)
