"""The Wi-Fi passphrase stays out of the host by structure, not only by masking.

PIN-05 (test_wifi_safety.py) runs with the passphrase registered in ``ctx.secrets``, so
the command logs mask it (D-06). This module runs the same failing-nmcli flow with that
registration bypassed: the passphrase still reaches neither the Failure text, any file of
the run output or of ``<remote>``, the rest of the DUT's fake root, nor any report text.
A leak that only masking hides fails here. The frozen helpers are imported, never copied.
"""
from pathlib import Path

import pytest

from fone_testing.domains.networking.wifi.client import WifiClient
from fone_testing.infrastructure.equipment.mikrotik import MikroTik
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.device_root import FakeRoot, nmcli_calls, wifi_failure, write_interpreter
from tests.framework.fakes.frozen.network_tools import write_network_tools
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context, reported_text
from tests.framework.fakes.wifi import FakeBroker

# Letters, digits and a hyphen only, and none of the words a scrubbing rule keys on.
CANARY = 'StructuralLeakCanary-k3Vt58'
FAILING = {'load': ('connection load', 'load'), 'up': ('connection up', 'activation')}
FAKE_TOOL_RECORDS = ('nmcli-state.json', 'calls.jsonl')


@pytest.mark.parametrize('case', sorted(FAILING))
def test_failing_nmcli_leaks_nothing_even_without_secret_masking(tmp_path, capsys, monkeypatch, case):
    failing, failed_step = FAILING[case]
    monkeypatch.setattr(WifiClient, '_register_passphrases', lambda self, aps: None)
    fake_root = FakeRoot(tmp_path / 'root')
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    tools = write_network_tools(tmp_path / 'tools', fake_root, {'fail': failing, 'canary': CANARY})
    ctx = local_context(tmp_path / 'output', tmp_path / 'remote', shims, interpreter, tools)
    ctx.output.mkdir(parents=True, exist_ok=True)
    with MikroTik(FakeBroker()) as router:
        ap = router.create('LeakStructure', band='2ghz', security='wpa2', passphrase=CANARY)
        with pytest.raises(Failure) as raised:
            ctx.dut.wifi.connect(ap)
    captured = capsys.readouterr()

    # The bypass holds: no secret list knows the canary, so nothing masks it.
    assert not [secret for secret in ctx.secrets if CANARY in secret]
    # Non-vacuity, as in the pin: the canary reached nmcli, which printed it on both streams.
    calls = nmcli_calls(fake_root)
    events = [call for call in calls if isinstance(call, dict)]
    failing_calls = [call for call in calls if isinstance(call, list) and call[1:3] == failing.split()]
    assert any(event['event'] == 'psk-seen' for event in events), calls
    printed = [event for event in events if event['event'] == 'canary-printed']
    assert len(printed) == 1 and printed[0]['streams'] == ['stdout', 'stderr'], events
    assert printed[0]['call'] in failing_calls
    assert wifi_failure(ctx.output) == failed_step

    remote = Path(ctx.remote)
    assert any(path.is_file() for path in remote.rglob('*')), 'nothing reached <remote>: the scan would be vacuous'
    assert sorted(ctx.output.glob('*.log')), 'no command log was written: the scan would be vacuous'
    reported = reported_text(ctx)
    assert reported, 'no report step was recorded: the scan would be vacuous'

    def scanned(path):
        return path.is_file() and not (path.parent == fake_root.root and path.name in FAKE_TOOL_RECORDS)

    assert CANARY not in str(raised.value)
    leaked = [str(path) for top in (ctx.output, remote, fake_root.root) for path in sorted(top.rglob('*'))
              if scanned(path) and CANARY.encode() in path.read_bytes()]
    assert leaked == []
    assert [text for text in reported if CANARY in text] == []
    assert CANARY not in captured.out + captured.err
