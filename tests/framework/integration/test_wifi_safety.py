"""PIN-05: the Wi-Fi safety guarantees nothing else tests (research pin tests P-06 and P-07).

P-07: the emergency cleanup copy the Wi-Fi scenario file arms as a systemd timer runs
alone, exactly as the timer starts it, and restores the saved Wi-Fi state. "Alone" is
checked twice: the file imports nothing outside the standard library, and the
interpreter it is started through cannot see this checkout or site-packages.
P-06: a passphrase that a failing nmcli prints reaches neither the host failure, the
command log, any other file of the run output, any file under ``<remote>`` (which
``Suite.collect`` archives into the uploaded DUT evidence), the rest of the DUT's fake
root, nor any report step or attachment, by structure alone: the canary is never handed
to a sanitizer or secret list and is shaped so no scrubbing rule masks it.

The device file is named only through tests/framework/fakes/device_root.py, so a later
phase that moves it retargets that fake and must pass these pins unedited.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.runtime.errors import Failure
from tests.framework.fakes import frozen
from tests.framework.fakes.device_root import (FakeRoot, device_closure, device_file, nmcli_calls, wifi_failure,
                                               write_interpreter)
from tests.framework.fakes.frozen import guard, network_tools, standalone, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.network_tools import write_network_tools
from tests.framework.fakes.frozen.standalone import STANDALONE_PROBE, foreign_imports
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context, reported_text
from tests.framework.fakes.wifi import FakeBroker

FROZEN = Path(frozen.__file__).parent

SESSION = '5c0ffee05c0ffee05c0ffee05c0ffee0'
PROFILE = '0b7a6c1e-5f0d-4d3a-9c2b-7e1f00000507'
PREVIOUS = '3d2c1b0a-9f8e-4d7c-8b6a-5e4f00000507'
# Letters, digits and a hyphen only, and none of the words a scrubbing rule keys on.
CANARY = 'Pin05LeakCanary-q8Zr41'
# The nmcli call that fails, and the step of the scenario the failure is classified at.
FAILING = {'load': ('connection load', 'load'), 'up': ('connection up', 'activation')}
# The fake nmcli's state (it is given the canary) and its call record, at the fake root's top.
FAKE_TOOL_RECORDS = ('nmcli-state.json', 'calls.jsonl')


# sha256 of every frozen file this module relies on, each file whole (D-02).
FROZEN_DIGESTS = {
    '__init__.py': 'fcf726a4efc0d5f8ef93c34a29076f73a553f0d3109d49d92d5c081cd48ac0b9',
    'guard.py': 'ee2588385ed74e384adf63d1a2f2b2a541b0cd1a0dda1153359b7838e8c2e62e',
    'network_tools.py': 'a8cccf3427b5097648438f85c6c85a3374b7eda6f05aa6fab16456bf769efd1e',
    'standalone.py': '266d83b159714d931a138a49a17a45d0ebb171264430990ce4e27fb5b7a53a60',
    'sudo_shim.py': '6164b4192acbcbd7448ad97f3ec5632d17a7c69fa3bbb5ab9b3c533ebb4817bb',
}
FROZEN_MODULES = (frozen, guard, network_tools, standalone, sudo_shim)


def check_frozen_contract():
    """Every frozen file is unchanged and still holds what it defines (no adapter rebound a name)."""
    digests = {name: hashlib.sha256((FROZEN / name).read_bytes()).hexdigest() for name in FROZEN_DIGESTS}
    assert digests == FROZEN_DIGESTS
    rebound = {module.__name__: rebound_names(module) for module in FROZEN_MODULES}
    assert {name: names for name, names in rebound.items() if names} == {}


@pytest.fixture(scope='module', autouse=True)
def frozen_contract():
    check_frozen_contract()
    yield
    check_frozen_contract()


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
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    alone = tmp_path / 'alone'
    alone.mkdir()
    copy = alone / 'cleanup.py'
    # The scenario arms a copy of its own file, nothing else, so the copy is the file alone.
    shutil.copyfile(device_file('wifi.py'), copy)
    device_state = '/run/fone-wifi-' + SESSION + '/state.json'
    state = fake_root.path(device_state)
    state.parent.mkdir()
    state.write_text(json.dumps({'interface': 'wlan0', 'radio': 'disabled', 'autoconnect': 'no',
                                 'previous': previous, 'profiles': [PROFILE]}))
    # The temporary profile file the cleanup removes by its device path (it lies under /run).
    keyfile = fake_root.path('/run/NetworkManager/system-connections/fone-wifi-' + PROFILE + '.nmconnection')
    keyfile.write_text('[connection]\n')
    # Exactly as the armed timer starts it: no PYTHONPATH, no site-packages, nothing beside the file.
    proc = subprocess.run([str(interpreter / 'python3'), '-I', '-B', str(copy), '--cleanup', device_state],
                          cwd=alone, env={'PATH': os.pathsep.join([str(tools), os.environ.get('PATH', '')])},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    restore = (['connection', 'up', 'uuid', PREVIOUS, 'ifname', 'wlan0'] if previous != '--'
               else ['device', 'disconnect', 'wlan0'])
    assert_in_order(nmcli_argv(fake_root), ['connection', 'delete', 'uuid', PROFILE], restore,
                    ['radio', 'wifi', 'off'], ['device', 'set', 'wlan0', 'autoconnect', 'no'])
    assert not keyfile.exists()
    assert not state.exists()
    assert not state.parent.exists()
    assert sorted(path.name for path in alone.iterdir()) == ['cleanup.py']


def test_wifi_file_imports_only_the_standard_library():
    # The armed cleanup is a copy of this one file, so not even a deployed sibling is importable.
    assert device_closure('wifi.py')[0] == device_file('wifi.py')
    assert foreign_imports(device_file('wifi.py').read_text()) == []


def test_files_started_as_files_cannot_see_this_checkout(tmp_path):
    # Non-vacuity of the standalone runs: the interpreter they start through hides the editable install.
    interpreter = write_interpreter(tmp_path / 'interpreter', FakeRoot(tmp_path / 'root'))
    alone = tmp_path / 'alone'
    alone.mkdir()
    (alone / 'probe.py').write_text(STANDALONE_PROBE)
    proc = subprocess.run([str(interpreter / 'python3'), '-I', '-B', str(alone / 'probe.py')], cwd=alone,
                          env={'PATH': os.environ.get('PATH', '')}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout.splitlines()[-1]) == {'visible': [], 'site': False}


@pytest.mark.parametrize('case', sorted(FAILING))
def test_failing_nmcli_never_carries_the_passphrase_to_the_host(tmp_path, capsys, case):
    failing, failed_step = FAILING[case]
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
    assert wifi_failure(ctx.output) == failed_step

    # The structural guarantee: nothing the host keeps or shows carries the passphrase.
    # Scanned: the run output (reply, command logs), everything under <remote> (Suite.collect
    # archives it into the uploaded DUT evidence), the rest of the DUT's fake root, and every
    # text a report step or attachment would carry. Only the fake nmcli's own state and call
    # record hold the canary by design.
    remote = Path(ctx.remote)
    assert any(path.is_file() for path in remote.rglob('*')), 'nothing reached <remote>: the scan would be vacuous'
    reported = reported_text(ctx)
    assert reported, 'no report step was recorded: the scan would be vacuous'

    def scanned(path):
        return path.is_file() and not (path.parent == fake_root.root and path.name in FAKE_TOOL_RECORDS)

    assert CANARY not in str(raised.value)
    leaked = [str(path) for top in (ctx.output, remote, fake_root.root) for path in sorted(top.rglob('*'))
              if scanned(path) and CANARY.encode() in path.read_bytes()]
    assert leaked == []
    assert [text for text in reported if CANARY in text] == []
    assert CANARY not in captured.out
    assert CANARY not in captured.err
    assert list(fake_root.path('/run/NetworkManager/system-connections').iterdir()) == []


def test_frozen_fake_contract_is_unchanged():
    check_frozen_contract()
