"""Bounded NDJSON subprocess streams with unconditional local process cleanup."""
import json
import os
import select
import subprocess
import time


class JsonProcess:
    def __init__(self, argv, *, timeout=35, env=None):
        self.argv, self.timeout, self.env = argv, timeout, env
        self.process = None
        self.pending = bytearray()

    def __enter__(self):
        self.process = subprocess.Popen(self.argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, env=self.env)
        self.deadline = time.monotonic() + self.timeout
        return self

    def read(self):
        while b'\n' not in self.pending:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], max(0, remaining))[0]:
                raise TimeoutError('Remote diagnostic process did not reply before its deadline')
            chunk = os.read(self.process.stdout.fileno(), 4096)
            if not chunk:
                raise RuntimeError('Remote diagnostic process closed output without a complete JSON reply '
                                   f'(exit={self.process.poll()})')
            self.pending.extend(chunk)
            if len(self.pending) > 64 * 1024:
                raise ValueError('Remote diagnostic response exceeds its size limit')
        line, _, self.pending = self.pending.partition(b'\n')
        value = json.loads(line)
        if not isinstance(value, dict) or 'error' in value:
            raise RuntimeError('Remote diagnostic failed: ' + str(value.get('error', 'invalid reply'))
                               if isinstance(value, dict) else 'Invalid remote diagnostic reply')
        return value

    def finish(self):
        code = self.process.wait(timeout=max(.001, self.deadline-time.monotonic()))
        if code:
            raise RuntimeError('Remote diagnostic process failed with exit ' + str(code))

    def __exit__(self, *exception):
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
        finally:
            self.process.stdout.close()
