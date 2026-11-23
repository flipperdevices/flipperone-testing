"""PIN-05: the Wi-Fi safety guarantees nothing else tests (research pin tests P-06 and P-07).

P-07: the emergency cleanup copy the Wi-Fi scenario file arms as a systemd timer runs
alone, exactly as the timer starts it, and restores the saved Wi-Fi state.
P-06: a passphrase that a failing nmcli prints reaches neither the host failure, the
command log nor any other file of the run output, by structure alone: the canary is
never handed to a sanitizer or secret list and is shaped so no scrubbing rule masks it.

The device file is named only through tests/framework/fakes/device_root.py, so a later
phase that moves it retargets that fake and must pass these pins unedited.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.device_root import (FakeRoot, device_file, nmcli_calls, write_interpreter,
                                               write_network_tools)
from tests.framework.fakes.local_dut import local_context, write_shims
from tests.framework.fakes.wifi import FakeBroker

FAKES = Path(__file__).resolve().parents[1] / 'fakes'

# sha256 of every frozen-contract segment of the fakes this module depends on.
FROZEN_FAKE_DIGESTS = {
    'device_root.py:remap-prefixes': 'ce51ca22f99baa7ed5038a7bacb7fab740436bda93797d951b41af1a0e2e10e4',
    'device_root.py:network-tools': 'b8d608d444f6c88774ab7547bd2a1d2a9fef6a8d82c302aa9a6cf6e13454a1be',
}

MARKER = re.compile(r'# frozen-contract: (begin|end) ([a-z0-9-]+)')
SESSION = '5c0ffee05c0ffee05c0ffee05c0ffee0'
PROFILE = '0b7a6c1e-5f0d-4d3a-9c2b-7e1f00000507'
PREVIOUS = '3d2c1b0a-9f8e-4d7c-8b6a-5e4f00000507'
# Letters, digits and a hyphen only, and none of the words a scrubbing rule keys on.
CANARY = 'Pin05LeakCanary-q8Zr41'
FAILING_STAGES = {'connection load': 'connection 1: loading profile',
                  'connection up': 'connection 1: activation and DHCP'}


def frozen_segments(path):
    """``{'<file>:<name>': text}`` of every segment between its begin and end markers."""
    segments, name, lines = {}, None, []
    for line in path.read_text(encoding='utf-8').splitlines(keepends=True):
        match = MARKER.fullmatch(line.rstrip('\n'))
        if match is None:
            if name is not None:
                lines.append(line)
            continue
        kind, marker = match.groups()
        key = path.name + ':' + marker
        if kind == 'begin':
            assert name is None and key not in segments, f'unbalanced or repeated frozen segment {key}'
            name, lines = key, []
        else:
            assert name == key, f'frozen segment end {key} does not close {name}'
            segments[key], name = ''.join(lines), None
    assert name is None, f'frozen segment {name} is not closed'
    return segments


def nmcli_argv(fake_root):
    """The nmcli calls in order, without the program name and the leading --wait."""
    return [call[1:] for call in nmcli_calls(fake_root) if isinstance(call, list) and call[0] == 'nmcli']


def assert_in_order(calls, *expected):
    position = -1
    for call in expected:
        assert call in calls[position + 1:], f'{call} missing after position {position} in {calls}'
        position = calls.index(call, position + 1)


@pytest.mark.parametrize('previous', [PREVIOUS, '--'], ids=['previous-connection', 'no-previous-connection'])
def test_wifi_cleanup_copy_alone_restores_saved_state(tmp_path, previous):
    fake_root = FakeRoot(tmp_path / 'root')
    tools = write_network_tools(tmp_path / 'tools', fake_root,
                                {'previous': previous, 'radio': 'enabled', 'autoconnect': 'yes', 'loaded': [PROFILE]})
    alone = tmp_path / 'alone'
    alone.mkdir()
    copy = alone / 'cleanup.py'
    shutil.copyfile(device_file('wifi.py'), copy)
    state = fake_root.path('/run/fone-wifi-' + SESSION + '/state.json')
    state.parent.mkdir()
    state.write_text(json.dumps({'interface': 'wlan0', 'radio': 'disabled', 'autoconnect': 'no',
                                 'previous': previous, 'profiles': [PROFILE]}))
    # Exactly as the armed timer starts it: no PYTHONPATH, nothing beside the file.
    proc = subprocess.run([sys.executable, '-I', '-B', str(copy), '--cleanup', str(state)], cwd=alone,
                          env={'PATH': os.pathsep.join([str(tools), os.environ.get('PATH', '')])},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    restore = (['connection', 'up', 'uuid', PREVIOUS, 'ifname', 'wlan0'] if previous != '--'
               else ['device', 'disconnect', 'wlan0'])
    assert_in_order(nmcli_argv(fake_root), ['connection', 'delete', 'uuid', PROFILE], restore,
                    ['radio', 'wifi', 'off'], ['device', 'set', 'wlan0', 'autoconnect', 'no'])
    assert not state.exists()
    assert not state.parent.exists()
    assert sorted(path.name for path in alone.iterdir()) == ['cleanup.py']


@pytest.mark.parametrize('failing', sorted(FAILING_STAGES))
def test_failing_nmcli_never_carries_the_passphrase_to_the_host(tmp_path, capsys, failing):
    fake_root = FakeRoot(tmp_path / 'root')
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    tools = write_network_tools(tmp_path / 'tools', fake_root, {'fail': failing, 'canary': CANARY})
    ctx = local_context(tmp_path / 'output', tmp_path / 'remote', shims, interpreter, tools)
    ctx.output.mkdir(parents=True, exist_ok=True)
    # The passphrase goes to the AP and the DUT only: no sanitizer or secret list knows it.
    with MikroTik(FakeBroker()) as router:
        ap = router.create('PinFiveNetwork', band='2ghz', security='wpa2', passphrase=CANARY)
        with pytest.raises(Failure) as raised:
            ctx.dut.wifi.connect(ap)
    captured = capsys.readouterr()

    # Non-vacuity: the canary reached nmcli, and nmcli printed it on both streams.
    calls = nmcli_calls(fake_root)
    events = [call for call in calls if isinstance(call, dict)]
    failing_calls = [call for call in calls if isinstance(call, list) and call[1:3] == failing.split()]
    assert any(event['event'] == 'psk-seen' for event in events), calls
    assert failing_calls, calls
    printed = [event for event in events if event['event'] == 'canary-printed']
    assert len(printed) == 1 and printed[0]['streams'] == ['stdout', 'stderr'], events
    assert printed[0]['call'] in failing_calls
    replies = sorted(ctx.output.glob('wifi-*-1.json'))
    assert len(replies) == 1, sorted(path.name for path in ctx.output.iterdir())
    reply = json.loads(replies[0].read_text())
    assert reply['status'] == 'failed'
    assert reply['diagnostics']['stage'] == FAILING_STAGES[failing]

    # The structural guarantee: nothing the host keeps or shows carries the passphrase.
    assert CANARY not in str(raised.value)
    leaked = [str(path.relative_to(ctx.output)) for path in sorted(ctx.output.rglob('*'))
              if path.is_file() and CANARY.encode() in path.read_bytes()]
    assert leaked == []
    assert CANARY not in captured.out
    assert CANARY not in captured.err
    assert list(fake_root.path('/run/NetworkManager/system-connections').iterdir()) == []


def test_frozen_fake_contract_is_unchanged():
    digests = {key: hashlib.sha256(text.encode('utf-8')).hexdigest()
               for key, text in frozen_segments(FAKES / 'device_root.py').items()}
    assert digests == FROZEN_FAKE_DIGESTS
