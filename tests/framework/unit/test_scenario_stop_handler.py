"""The scenario SIGTERM handler: raise once, disarm after the body, restore when the entry point returns.

The first SIGTERM has to raise, so that the scenario's own ``finally`` blocks start its
cleanup; a second one has to return, or it aborts that cleanup half-way (Kodi left stopped,
a loop device left attached). Once the scenario body is over no signal may raise, or a
traceback replaces the reply. The entry point (``_panel.serve`` for the product scenarios,
``_profile_volume.serve`` for the profile scenarios) installs the handler and restores the
previous one, because tests and other in-process callers keep their own.
"""
import io
import json
import signal
import sys

import pytest

from tests.framework.fakes.device_signals import CLEANUP_STEPS
from tests.framework.fakes.scenario_loader import load

_panel = load('_panel')
mediabox_service = load('mediabox_service')
_profile_volume = load('_profile_volume')
profile_tools_lifecycle = load('profile_tools_lifecycle')

# family -> (module of the scenario function, its name, the module that records the journal and prints the reply,
#            request, interruption text)
FAMILIES = {
    'product': (mediabox_service, 'mediabox', _panel, {},
                'Application scenario interrupted; cleaning its owned resources'),
    'profile': (profile_tools_lifecycle, 'profile_lifecycle', _profile_volume, {},
                'Profile scenario interrupted; restoring owned mounts and loop device'),
}
FIRST_STEP = 'Stop what the scenario owns'


@pytest.fixture
def sentinel():
    """A SIGTERM handler of the test's own, so a broken handler under test can never stop pytest."""
    calls = []

    def handler(signum, frame):
        calls.append(signum)

    original = signal.signal(signal.SIGTERM, handler)
    try:
        yield handler, calls
    finally:
        signal.signal(signal.SIGTERM, original)


def start(monkeypatch, family, body):
    module, name, _, request, _ = FAMILIES[family]
    monkeypatch.setattr(module, name, body)
    monkeypatch.setattr(module.sys, 'stdin', io.StringIO(json.dumps(request)))


def main(family):
    """The family's entry point as the device starts it; its exit code."""
    if family == 'product':
        return _panel.serve(['run'], mediabox_service.scenario, ())
    return _profile_volume.serve(['run'], profile_tools_lifecycle.scenario, ())


def verdict(reply):
    """``(passed, value or error)`` of a reply envelope."""
    passed = reply['status'] == 'passed'
    return passed, reply['value'] if passed else reply['error']


def interrupted_body(family, signals_in_cleanup):
    """A scenario that is stopped in its first step and gets ``signals_in_cleanup`` more SIGTERMs while cleaning."""
    journal = FAMILIES[family][2]

    def body():
        try:
            with journal.step(FIRST_STEP):
                signal.raise_signal(signal.SIGTERM)
        finally:
            with journal.step(CLEANUP_STEPS[family]):
                for _ in range(signals_in_cleanup):
                    signal.raise_signal(signal.SIGTERM)
    return body


def reply_of(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    return json.loads(lines[0])


@pytest.mark.parametrize('family', FAMILIES)
def test_a_second_sigterm_does_not_abort_the_cleanup(monkeypatch, capsys, sentinel, family):
    start(monkeypatch, family, interrupted_body(family, 1))
    assert main(family) == 1
    reply = reply_of(capsys)
    assert verdict(reply) == (False, FAMILIES[family][4])
    assert [(row['title'], row['status']) for row in reply['steps']] == [
        (FIRST_STEP, 'failed'), (CLEANUP_STEPS[family], 'passed')]
    assert sentinel[1] == []


@pytest.mark.parametrize('family', FAMILIES)
def test_one_sigterm_interrupts_the_scenario_and_runs_its_cleanup(monkeypatch, capsys, sentinel, family):
    start(monkeypatch, family, interrupted_body(family, 0))
    assert main(family) == 1
    reply = reply_of(capsys)
    assert verdict(reply) == (False, FAMILIES[family][4])
    # The envelope names the interruption.
    assert reply['error_code'] == 'interrupted'
    assert [(row['title'], row['status']) for row in reply['steps']] == [
        (FIRST_STEP, 'failed'), (CLEANUP_STEPS[family], 'passed')]
    assert sentinel[1] == []


class SignallingJson:
    """The replying module's ``json``: the first ``dumps`` (the reply) receives a SIGTERM first."""

    def __init__(self):
        self.signalled = False

    def dumps(self, value):
        if not self.signalled:
            self.signalled = True
            signal.raise_signal(signal.SIGTERM)
        return json.dumps(value)

    def __getattr__(self, name):
        return getattr(json, name)


@pytest.mark.parametrize('family', FAMILIES)
def test_a_sigterm_after_the_scenario_returned_never_replaces_the_reply(monkeypatch, capsys, sentinel, family):
    start(monkeypatch, family, lambda: {'observed': True})
    proxy = SignallingJson()
    monkeypatch.setattr(FAMILIES[family][2], 'json', proxy)
    assert main(family) == 0
    assert proxy.signalled
    assert verdict(reply_of(capsys)) == (True, {'observed': True})
    # The entry point's own handler took the signal and let it go.
    assert sentinel[1] == []


@pytest.mark.parametrize('family', FAMILIES)
def test_main_restores_the_previous_sigterm_handler(monkeypatch, capsys, sentinel, family):
    start(monkeypatch, family, interrupted_body(family, 1))
    assert main(family) == 1
    assert signal.getsignal(signal.SIGTERM) is sentinel[0]
    reply_of(capsys)


class FlushRecorder(io.StringIO):
    """The entry point's stdout: at each flush it records what was written and the SIGTERM handler then."""

    def __init__(self):
        super().__init__()
        self.flushes = []

    def flush(self):
        self.flushes.append((self.getvalue(), signal.getsignal(signal.SIGTERM)))
        super().flush()


@pytest.mark.parametrize('family', FAMILIES)
def test_the_reply_line_is_flushed_before_the_previous_handler_is_back(monkeypatch, sentinel, family):
    # Started as a file the previous handler is SIG_DFL: a SIGTERM after the restore ends the
    # process at once, and a reply still in the buffer would be lost.
    start(monkeypatch, family, lambda: {'observed': True})
    stdout = FlushRecorder()
    monkeypatch.setattr(sys, 'stdout', stdout)
    assert main(family) == 0
    line = stdout.getvalue()
    assert line.endswith('\n') and verdict(json.loads(line)) == (True, {'observed': True})
    assert [handler is not sentinel[0] for text, handler in stdout.flushes if text == line] == [True]
