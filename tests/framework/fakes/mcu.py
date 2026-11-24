"""Synthetic MCU CLI replies for the diagnostics added on top of the runtime smoke."""
import time


def uptime_reply(started, *, now=None):
    elapsed = (time.monotonic() if now is None else now) - started
    seconds = 100 + int(elapsed)
    return f'Uptime: {seconds // 3600}h{seconds // 60 % 60}m{seconds % 60}s\n'

TOP_ROW = '%-25s %-20s %-10s %5d   0x%08x %6d %10d %7d %5.1f\r\n'
TOP = ('Threads: 2, ISR Time: 0.10%, Uptime: 0h1m40s\r\n'
       'Heap: total 2000, free 1000, minimum 900, max block 500\r\n\r\n'
       'AppID                     Name                 State       Prio  Stack start  Stack  Stack Min    Heap  %CPU\r\n'
       + TOP_ROW % ('cli_uart', 'Cli Uart Shell', 'Running', 16, 0x20001000, 4096, 2048, 512, 1.5)
       + TOP_ROW % ('', 'IDLE', 'Ready', 0, 0x20002000, 512, 256, 0, 97.3))


def i2c_scan(bus, present):
    rows = ''.join('%02x | ' % (row * 16) + '  '.join('@' if row * 16 + column in present else '.'
                                                      for column in range(16)) + '\r\n' for row in range(8))
    return f'Scanning {bus} bus (i2c0):\r\n     0  1  2  3  4  5  6  7  8  9  A  B  C  D  E  F\r\n' + rows


REPLIES = {
    'top 0': TOP,
    'dmesg': '120 [I][Power] ready\r\n130 [W][Pd] no source capabilities\r\n',
    'desktop list_apps': 'Available apps:\r\n\tCPU app: Start (cpu_app_start)\r\n\tCPU app: MaskROM (cpu_app_maskrom)\r\n',
    'hmi_test haptic 47 300': 'Testing haptic effect 47 for duration 300 ms\r\nHaptic effect played.\r\nRET: 0\r\n',
    'i2c search main': i2c_scan('main', {0x20, 0x22, 0x45, 0x47, 0x55, 0x6b}),
}
