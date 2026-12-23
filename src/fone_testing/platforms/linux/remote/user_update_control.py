#!/usr/bin/env python3
"""Fence a possibly delayed launch and drain its systemd cgroup independently of SSH."""
import json
from pathlib import Path
import re
import subprocess
import sys


def stop(unit, expected_boot):
    if not re.fullmatch(r'fone-(?:user-(?:update|boot)-[a-f0-9]{32}|mcu-update)-[a-f0-9]{32}\.service', unit):
        raise ValueError('Invalid owned update unit')
    if not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', expected_boot):
        raise ValueError('Invalid recorded boot ID')
    if not Path('/sys/fs/cgroup/cgroup.controllers').is_file():
        raise RuntimeError('Update writer recovery requires cgroup v2')
    current_boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    # A cached boot ID can predate this unit's actual launch. Always fence and
    # drain the unique unit on the current kernel, even after an unexpected reboot.
    fence = Path('/run') / (unit + '.cancelled')
    fence.touch(mode=0o600, exist_ok=True)
    # Keep the fence until the kernel exits, including after probe-file cleanup.
    # A delayed systemd-run then fails ExecCondition instead of starting a writer.
    units = ([unit.removesuffix('.service') + '.timer'] if unit.startswith('fone-user-boot-') else []) + [unit]
    subprocess.run(['systemctl', 'stop', *units], stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, timeout=30, check=False)
    states = {}
    for owned in units:
        state = subprocess.run(['systemctl', 'show', owned, '--property=LoadState,ActiveState,MainPID,ControlPID,Job'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=True)
        values = dict(row.split('=', 1) for row in state.stdout.decode().splitlines() if '=' in row)
        states[owned] = values
        if (values.get('LoadState') != 'not-found' and (
                values.get('ActiveState') not in ('inactive', 'failed') or values.get('Job')
                or (owned.endswith('.service') and (
                    values.get('MainPID') != '0' or values.get('ControlPID') != '0')))):
            raise RuntimeError('Owned update/boot unit is not stopped: ' + str(values))
    events = Path('/sys/fs/cgroup/system.slice') / unit / 'cgroup.events'
    if events.exists() and dict(row.split() for row in events.read_text().splitlines()).get('populated') != '0':
        raise RuntimeError('Owned update cgroup still has processes')
    return {'unit': unit, 'stopped': True, 'fenced': True, 'state': states[unit],
            'timer_state': states.get(unit.removesuffix('.service') + '.timer'),
            'new_kernel': current_boot != expected_boot}


def probe(request):
    return [stop(unit, boot) for unit, boot in request['owned']]


if __name__ == '__main__':
    try:
        print(json.dumps({'status': 'passed', 'value': stop(*sys.argv[1:])}))
    except Exception as error:
        print(json.dumps({'status': 'failed', 'error': str(error)}))
        raise SystemExit(1)
