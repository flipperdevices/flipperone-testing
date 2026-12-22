"""Bounded execution of the pinned official MCU updater on Linux."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

WORKSPACE = re.compile(r'/var/tmp/fone-nightly-[0-9a-f]{12}/mcu-recovery-[0-9a-f]{32}')


class BoundedLog(io.TextIOBase):
    def __init__(self):
        self.head, self.tail, self.aborted, self.done = '', '', False, False

    def write(self, text):
        self.aborted |= 'Aborting previous update' in self.tail + text
        self.done |= bool(re.search(r'State:\s*DONE', self.tail + text))
        self.head += text[:max(0, 4096 - len(self.head))]
        self.tail = (self.tail + text)[-16384:]
        return len(text)

    def getvalue(self):
        return self.head + '\n[bounded tail]\n' + self.tail


def read_status(module):
    device = module['McuI2C']('/dev/i2c-0')
    try:
        state, error = module['get_state_valid'](device)
        return {'state': int(state), 'error': int(error),
                'boot_status': device.read_register(module['Reg'].BOOT_STATUS),
                'reset_mode': device.read_register(module['Reg'].SYSTEM_RESET_MODE)}
    finally:
        device.close()


def send(module, root, *, interrupt=False):
    if interrupt:
        original_write = module['McuI2C'].write_block

        def write_block(device, address, data):
            if address != module['Reg'].FW_DATA:
                raise RuntimeError('Unexpected update data register')
            original_write(device, address, data)
            # updater.iter_blocks appends a little-endian index and CRC.
            # Internal retries restart at index zero.
            if int.from_bytes(data[-4:-2], 'little') == 127:
                print('FONE_SENDER_INTERRUPTED:128', flush=True)
                os._exit(86)

        module['McuI2C'].write_block = write_block
    original = sys.argv
    try:
        sys.argv = [str(root / 'updater.py'), '--bus', '/dev/i2c-0', '--file', str(root / 'normal.bin'),
                    '--reset-mode', '1', '--reset-delay', '0']
        try:
            return module['main']()
        except SystemExit as error:
            return error.code
    finally:
        sys.argv = original


def interrupt_sender(module, root, hashes):
    process = subprocess.run(
        [sys.executable, '-I', '-B', '-u', __file__, 'send-interrupted', str(root), json.dumps(hashes)],
        capture_output=True, text=True, timeout=90)
    deadline = time.monotonic() + 8
    after = read_status(module)
    while after['state'] == 1 and time.monotonic() < deadline:
        time.sleep(.1)
        after = read_status(module)
    output = process.stdout + process.stderr
    return {'after': after, 'exit_code': process.returncode,
            'blocks': 128 if 'FONE_SENDER_INTERRUPTED:128' in output else 0, 'log': output[-16384:]}


def run(action, directory, hashes):
    root = Path(directory)
    if not WORKSPACE.fullmatch(str(root)):
        raise ValueError('Invalid recovery workspace')
    for name in ('normal.bin', 'updater.py', 'periphery.whl', 'sender.py'):
        path = root / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != hashes[name]:
            raise ValueError('DUT recovery input digest mismatch: ' + name)
    sys.path.insert(0, str(root / 'periphery.whl'))
    module = runpy.run_path(str(root / 'updater.py'))
    if action == 'status':
        return read_status(module)
    if action == 'interrupt':
        return interrupt_sender(module, root, hashes)
    if action == 'send-interrupted':
        raise SystemExit(send(module, root, interrupt=True))
    if action != 'update':
        raise ValueError('Unknown MCU updater operation')
    output = BoundedLog()
    before = read_status(module)
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = send(module, root)
    return {'before': before, 'after': read_status(module), 'exit_code': 0 if code is None else code,
            'aborted_previous': output.aborted, 'done': output.done, 'log': output.getvalue()}


if __name__ == '__main__':
    print(json.dumps(run(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]))))
