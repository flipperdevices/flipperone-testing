"""Bounded MCU bus reads and reversible LED control; runs as root on the DUT.

Only version and LED registers are read. Never scan/dump read-to-clear IRQ or
power/reset registers. Writes go through the existing Linux LED driver; its sysfs path queues work.
I2C_RDWR uses one combined, adapter-locked transaction without unbinding drivers.
Started as ``mcu_interconnect.py exchange`` or ``mcu_interconnect.py led``.
"""
import ctypes
import fcntl
import json
from pathlib import Path
import re
import signal
import sys
import time

# The action words the host sends; any other argv is refused before the bus is touched.
ACTIONS = ('exchange', 'led')


class Message(ctypes.Structure):
    _fields_ = [('addr', ctypes.c_uint16), ('flags', ctypes.c_uint16),
                ('len', ctypes.c_uint16), ('buf', ctypes.POINTER(ctypes.c_ubyte))]


class Transfer(ctypes.Structure):
    _fields_ = [('msgs', ctypes.POINTER(Message)), ('nmsgs', ctypes.c_uint32)]


def mcu_device(root=Path('/sys/bus/i2c/devices')):
    found = [p for p in root.glob('*') if (p / 'of_node/compatible').is_file()
             and b'flipper,one-mcu' in (p / 'of_node/compatible').read_bytes().split(b'\0')]
    if len(found) != 1 or not re.fullmatch(r'\d+-0069', found[0].name):
        raise RuntimeError('Expected exactly one Flipper One MCU at I2C address 0x69')
    if (found[0] / 'driver').resolve().name != 'flipper-one-mcu':
        raise RuntimeError('The Flipper One MCU Linux driver is not bound')
    return found[0]


def read_register(device, register):
    if register not in (0x0080, 0x0310):
        raise ValueError('Register is outside the smoke read allowlist')
    bus = int(device.name.split('-')[0])
    # Linux regmap: 16-bit big-endian address, 16-bit little-endian value.
    address = (ctypes.c_ubyte * 2)(*register.to_bytes(2, 'big'))
    value = (ctypes.c_ubyte * 2)()
    messages = (Message * 2)(Message(0x69, 0, 2, address), Message(0x69, 1, 2, value))
    transfer = Transfer(messages, 2)
    with open(f'/dev/i2c-{bus}', 'r+b', buffering=0) as stream:
        count = fcntl.ioctl(stream, 0x0707, transfer)
    if count != 2:
        raise RuntimeError('Incomplete MCU I2C exchange')
    return int.from_bytes(bytes(value), 'little')


def wait_register(device, expected, read, timeout=1.0):
    # brightness_set_blocking is run asynchronously by the LED core. Sysfs
    # returning does not mean regmap_write has reached the MCU yet.
    deadline = time.monotonic() + timeout
    while True:
        observed = read(device, 0x0310)
        if observed == expected:
            return observed
        if time.monotonic() >= deadline:
            raise RuntimeError(f'MCU LED register did not reach {expected:#06x}; last value {observed:#06x}')
        time.sleep(0.01)


def control_led(device, led=Path('/sys/class/leds/flipper-one:rgb:link'), read=read_register):
    if (led / 'device').resolve().parent != device.resolve():
        raise RuntimeError('LED does not belong to the selected MCU')
    if (led / 'device/driver').resolve().name != 'flipper-one-leds':
        raise RuntimeError('Flipper One LED driver is not bound')
    if (led / 'multi_index').read_text().split() != ['red', 'green', 'blue']:
        raise RuntimeError('Unexpected MCU LED color ordering')
    brightness, intensity, trigger = (led / name for name in ('brightness', 'multi_intensity', 'trigger'))
    before = {'brightness': brightness.read_text().strip(), 'intensity': intensity.read_text().strip(),
              'trigger': re.search(r'\[([^]]+)\]', trigger.read_text()).group(1),
              'register': read(device, 0x0310)}
    values = []
    try:
        trigger.write_text('none')
        intensity.write_text('255 0 0')
        for level, expected in ((0, 0), (255, 0xf800)):
            brightness.write_text(str(level))
            values.append(wait_register(device, expected, read))
    finally:
        # Attempt every restoration even when one attribute write fails.
        errors = []
        for path, value in ((intensity, before['intensity']), (brightness, before['brightness']),
                            (trigger, before['trigger'])):
            try:
                path.write_text(value)
            except OSError as error:
                errors.append(str(error))
        if errors:
            raise RuntimeError('MCU LED restoration failed: ' + '; '.join(errors))
    restored = (brightness.read_text().strip() == before['brightness']
                and intensity.read_text().strip() == before['intensity']
                and f"[{before['trigger']}]" in trigger.read_text())
    # Active triggers may immediately resume changing the register.
    if before['trigger'] == 'none':
        restored = restored and wait_register(device, before['register'], read) == before['register']
    return {'register_values': values, 'restored': restored}


def exercise(action):
    device = mcu_device()
    if action == 'exchange':
        return {'protocol_version': read_register(device, 0x0080)}
    return control_led(device)


class Interrupted(RuntimeError):
    """The first SIGTERM; a RuntimeError, so the LED restoration in ``control_led`` still runs."""


def main():
    """Run one check and print its reply envelope: exit 0 passed, 1 failed, 2 refused before the bus is touched.

    The host's outer timeout sends SIGTERM. Only the first one raises, inside the check, so
    the LED restoration still runs; a second one must not abort that restoration, and none
    may replace the reply once the check is over. The previous handler is restored on return.
    """
    words = sys.argv[1:]
    if len(words) != 1 or words[0] not in ACTIONS:
        print(json.dumps({'status': 'failed', 'value': None, 'error': 'Expected one action of ' + ', '.join(ACTIONS),
                          'error_code': 'refused', 'diagnostics': {}, 'steps': []}))
        return 2
    stopping = []

    def terminate(signum, _frame):
        if not stopping:
            stopping.append(signum)
            raise Interrupted(f'MCU interconnect interrupted by signal {signum}')

    # Caught, never ignored.
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        try:
            try:
                value = exercise(words[0])
            finally:
                stopping.append('done')
        except Exception as error:
            reply = {'status': 'failed', 'value': None, 'error': f'{type(error).__name__}: {error}',
                     'diagnostics': {}, 'steps': []}
            if isinstance(error, Interrupted):
                reply['error_code'] = 'interrupted'
            print(json.dumps(reply), flush=True)
            return 1
        print(json.dumps({'status': 'passed', 'value': value, 'error': None, 'diagnostics': {}, 'steps': []}),
              flush=True)
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
