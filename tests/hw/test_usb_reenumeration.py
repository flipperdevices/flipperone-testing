"""Explicitly opted-in probe reset; the ordinary hardware suite skips it."""
import json
import os
from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.usb_reenumerate


def lease_identity():
    value = json.loads(Path(os.getenv('FO_LEASE', '/run/fo/lease.json')).read_text())
    assert isinstance(value.get('lease'), str) and value['lease'], 'Active lease identity is missing'
    dut = next((item for item in value.get('duts', []) if item.get('name') == 'dut0'), {})
    assert dut.get('uarts', {}).get('probe-cli'), 'Probe CLI is not part of this lease'
    assert dut.get('usb', {}).get('probe'), 'Probe USB is not part of this lease'
    return value['lease']


def run_fo(arguments, timeout):
    # fo validates the UART prompt and that restored nodes open for this lease.
    # Raw console replies are deliberately neither captured nor attached.
    try:
        result = subprocess.run(['fo', *arguments], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail(f'Probe {arguments[0]} exceeded its {timeout}-second limit', pytrace=False)
    assert result.returncode == 0, f'Probe {arguments[0]} failed with exit {result.returncode}'


def test_probe_usb_reset_preserves_lease(reporting):
    before = lease_identity()
    run_fo(['uart', 'dut0', 'probe-cli', 'settings info', '--timeout', '5'], 10)
    with reporting.step('Reset the leased probe USB device'):
        run_fo(['usbreset', 'dut0', 'probe'], 10)
    with reporting.step('Wait for probe CLI and USB nodes to reopen for the lease'):
        run_fo(['wait', 'dut0', 'probe-cli', '--timeout', '20'], 25)
        run_fo(['wait', 'dut0', 'probe-usb', '--timeout', '5'], 10)
    with reporting.step('Reopen the probe CLI and verify the same lease'):
        run_fo(['uart', 'dut0', 'probe-cli', 'settings info', '--timeout', '5'], 10)
        assert lease_identity() == before, 'Lease identity changed during probe USB reset'
