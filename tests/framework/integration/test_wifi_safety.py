"""PIN-05: the Wi-Fi safety guarantees nothing else tests (research pin tests P-06 and P-07).

P-07: the command the Wi-Fi scenario arms as its emergency systemd timer, taken from the
fake systemd-run exactly as the scenario passed it (today ``<python> <session>/cleanup.py
--cleanup <session>/state.json``, with no interpreter flags), runs as recorded and restores
the saved Wi-Fi state. Only the interpreter is replaced, by the interpreter fake (the DUT's
python3: no package, no site-packages), and the files the scenario removed again by their
snapshots. "Standalone" is also checked statically: the file imports nothing outside the
standard library.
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
import subprocess

import pytest

from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.runtime.errors import Failure
from tests.framework.fakes import frozen
from tests.framework.fakes.device_root import (FakeRoot, delivered_files, device_closure, device_file, nmcli_calls,
                                               wifi_failure, write_interpreter)
from tests.framework.fakes.frozen import guard, network_tools, standalone, sudo_shim
from tests.framework.fakes.frozen.guard import rebound_names
from tests.framework.fakes.frozen.network_tools import write_network_tools
from tests.framework.fakes.frozen.standalone import STANDALONE_PROBE, closure_differences, foreign_imports
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context, reported_text
from tests.framework.fakes.wifi import FakeBroker

FROZEN = Path(frozen.__file__).parent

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
    'network_tools.py': '5c4b17731da2ee251dd016dc3e2a6b9eae7172882f5e734578c01330fdd7b0cd',
    'standalone.py': '8229a627583583e30a0f3e5f33470631e505669ff002b07dc3099b160658dbbc',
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


def run_failing_scenario(tmp_path, fake_root, config):
    """Run today's Wi-Fi scenario through the real host path until its nmcli call fails; return the context."""
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    tools = write_network_tools(tmp_path / 'tools', fake_root, config)
    ctx = local_context(tmp_path / 'output', tmp_path / 'remote', shims, interpreter, tools)
    ctx.output.mkdir(parents=True, exist_ok=True)
    with MikroTik(FakeBroker()) as router:
        ap = router.create('PinFiveNetwork', band='2ghz', security='wpa2', passphrase=config['canary'])
        with pytest.raises(Failure) as raised:
            ctx.dut.wifi.connect(ap)
    return ctx, interpreter, tools, raised


@pytest.mark.parametrize('previous', [PREVIOUS, '--'], ids=['previous-connection', 'no-previous-connection'])
def test_the_armed_watchdog_command_restores_the_saved_state(tmp_path, previous):
    # P-07, Pitfall 7: what the scenario arms, not a command line this test builds. The scenario
    # runs through the real host path; the frozen fake systemd-run records the command it is asked
    # to run later and snapshots the files that command names (the scenario removes them itself
    # when it ends). The command is then run as recorded, from / of the fake root, after the
    # Wi-Fi is put back into the state a lost host would leave it in.
    fake_root = FakeRoot(tmp_path / 'root')
    ctx, interpreter, tools, _raised = run_failing_scenario(tmp_path, fake_root, {
        'fail': 'connection up', 'canary': 'ArmedWatchdogPassphrase7', 'previous': previous,
        'radio': 'disabled', 'autoconnect': 'no'})
    armed = sorted((fake_root.root / 'armed').iterdir())
    assert len(armed) == 1, armed
    # The watchdog is armed before the Wi-Fi is switched on and before any profile carrying the
    # passphrase is loaded: a host lost at any later point leaves a timer behind.
    calls = [call for call in nmcli_calls(fake_root) if isinstance(call, list)]
    position = {name: next((index for index, call in enumerate(calls) if match(call)), None) for name, match in (
        ('arm', lambda call: call[0] == 'systemd-run'),
        ('radio-on', lambda call: call[:4] == ['nmcli', 'radio', 'wifi', 'on']),
        ('load', lambda call: call[:3] == ['nmcli', 'connection', 'load']))}
    assert None not in position.values() and position['arm'] < min(position['radio-on'], position['load']), calls
    record = json.loads((armed[0] / 'armed.json').read_text())
    command, files = record['command'], record['files']
    assert Path(command[0]).name.lower().startswith('python'), command
    snapshots = {int(index): armed[0] / name for index, name in files.items()}
    states = [path for path in snapshots.values() if path.name.endswith('.json')]
    assert len(states) == 1, record
    saved = json.loads(states[0].read_text())
    profile = saved['profiles'][0]

    # The Wi-Fi as a lost host leaves it: radio on, autoconnect on, the temporary profile
    # loaded and active, its keyfile under /run.
    world = json.loads((fake_root.root / 'nmcli-state.json').read_text())
    world.update(radio='enabled', autoconnect='yes', active=profile, fail=None,
                 profiles={profile: {'ssid': '50696e', 'bssid': '02:00:00:00:00:05'}})
    (fake_root.root / 'nmcli-state.json').write_text(json.dumps(world))
    keyfile = fake_root.path('/run/NetworkManager/system-connections/fone-wifi-' + profile + '.nmconnection')
    keyfile.write_text('[connection]\n')

    # Exactly the recorded command: only the interpreter is the interpreter fake (the DUT's
    # python3 without this checkout), and files the scenario removed are their snapshots.
    argv = [str(interpreter / 'python3'), *(str(snapshots[index]) if index in snapshots else value
                                            for index, value in enumerate(command[1:], start=1))]
    proc = subprocess.run(argv, cwd=fake_root.root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          env={'PATH': os.pathsep.join([str(tools), os.environ.get('PATH', '')])}, timeout=120)
    assert proc.returncode == 0, (argv, proc.stdout + proc.stderr)
    world = json.loads((fake_root.root / 'nmcli-state.json').read_text())
    assert (world['radio'], world['autoconnect'], world['active']) == (saved['radio'], saved['autoconnect'], previous)
    assert profile not in world['profiles']
    assert not keyfile.exists()


@pytest.mark.parametrize('options', [
    ['--quiet', '--unit=fone-wifi-cleanup-x', '--on-active=300s', '--timer-property=AccuracySec=1s'],
    ['--quiet', '--unit', 'fone-wifi-cleanup-x', '--on-active', '300s', '--timer-property', 'AccuracySec=1s'],
    ['-u', 'fone-wifi-cleanup-x', '--on-active', '300s', '-p', 'AccuracySec=1s', '--'],
], ids=['equals-form', 'two-argument-form', 'short-options-and-separator'])
def test_the_fake_systemd_run_finds_the_armed_command_in_any_option_form(tmp_path, options):
    # Not a pin of the product: the fake must read every valid systemd-run option form alike.
    fake_root = FakeRoot(tmp_path / 'root')
    tools = write_network_tools(tmp_path / 'tools', fake_root, {})
    command = ['/usr/bin/python3', '/run/fone-wifi-x/cleanup.py', '--cleanup', '/run/fone-wifi-x/state.json']
    proc = subprocess.run([str(tools / 'systemd-run'), *options, *command], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    recorded = json.loads((fake_root.root / 'armed' / '1' / 'armed.json').read_text())
    assert recorded['command'] == command


def test_wifi_file_imports_only_the_dut_standard_library():
    # The armed cleanup is a copy of this one file, so not even a delivered sibling is importable:
    # only Python 3.13's standard library, and no dynamic import or exec/eval (none today).
    assert foreign_imports(device_file('wifi.py').read_text()) == []


def test_the_host_delivers_the_wifi_file_alone(tmp_path):
    assert device_closure('wifi.py') == (device_file('wifi.py'),)
    assert closure_differences(delivered_files('wifi.py', tmp_path), device_closure('wifi.py')) == []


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
