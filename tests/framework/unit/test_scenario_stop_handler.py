"""The family files' SIGTERM handler: raise once, disarm after the body, restore after main().

The first SIGTERM has to raise, so that the scenario's own ``finally`` blocks start its
cleanup; a second one has to return, or it aborts that cleanup half-way (Kodi left stopped,
a loop device left attached). Once the scenario body is over no signal may raise, or a
traceback replaces the reply. main() installs the handler and restores the previous one,
because tests and other in-process callers keep their own.
"""
import io
import json
import signal

import pytest

from tests.framework.fakes.device_signals import CLEANUP_STEPS
from tests.framework.fakes.scenario_loader import load

# family -> (module, scenario function main() dispatches to, request, interruption text)
FAMILIES = {
    'product': (load('product_features'), 'mediabox', {'action': 'mediabox'},
                'Application scenario interrupted; cleaning its owned resources'),
    'profile': (load('profile_features'), 'profile_lifecycle', {'action': 'profile-lifecycle'},
                'Profile scenario interrupted; restoring owned mounts and loop device'),
}
# family -> the module whose ``step`` records the scenario's journal
JOURNALS = {'product': load('_panel'), 'profile': FAMILIES['profile'][0]}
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
    module, name, request, _ = FAMILIES[family]
    monkeypatch.setattr(module, name, body)
    monkeypatch.setattr(module.sys, 'stdin', io.StringIO(json.dumps(request)))
    return module


def interrupted_body(module, family, signals_in_cleanup):
    """A scenario that is stopped in its first step and gets ``signals_in_cleanup`` more SIGTERMs while cleaning."""
    def body():
        try:
            with JOURNALS[family].step(FIRST_STEP):
                signal.raise_signal(signal.SIGTERM)
        finally:
            with JOURNALS[family].step(CLEANUP_STEPS[family]):
                for _ in range(signals_in_cleanup):
                    signal.raise_signal(signal.SIGTERM)
    return body


def reply_of(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    return json.loads(lines[0])


@pytest.mark.parametrize('family', FAMILIES)
def test_a_second_sigterm_does_not_abort_the_cleanup(monkeypatch, capsys, sentinel, family):
    module = FAMILIES[family][0]
    start(monkeypatch, family, interrupted_body(module, family, 1))
    assert module.main() == 1
    reply = reply_of(capsys)
    assert reply['ok'] is False and reply['error'] == FAMILIES[family][3]
    assert [(row['title'], row['status']) for row in reply['steps']] == [
        (FIRST_STEP, 'failed'), (CLEANUP_STEPS[family], 'passed')]
    assert sentinel[1] == []


@pytest.mark.parametrize('family', FAMILIES)
def test_one_sigterm_interrupts_the_scenario_and_runs_its_cleanup(monkeypatch, capsys, sentinel, family):
    module = FAMILIES[family][0]
    start(monkeypatch, family, interrupted_body(module, family, 0))
    assert module.main() == 1
    reply = reply_of(capsys)
    assert reply['ok'] is False and reply['error'] == FAMILIES[family][3]
    assert [(row['title'], row['status']) for row in reply['steps']] == [
        (FIRST_STEP, 'failed'), (CLEANUP_STEPS[family], 'passed')]
    assert sentinel[1] == []


class SignallingJson:
    """The family module's ``json``: the first ``dumps`` (the reply) receives a SIGTERM first."""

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
    module = FAMILIES[family][0]
    start(monkeypatch, family, lambda: {'observed': True})
    proxy = SignallingJson()
    monkeypatch.setattr(module, 'json', proxy)
    assert module.main() == 0
    assert proxy.signalled
    reply = reply_of(capsys)
    assert reply['ok'] is True and reply['observation'] == {'observed': True}
    # main()'s own handler took the signal and let it go.
    assert sentinel[1] == []


@pytest.mark.parametrize('family', FAMILIES)
def test_main_restores_the_previous_sigterm_handler(monkeypatch, capsys, sentinel, family):
    module = FAMILIES[family][0]
    start(monkeypatch, family, interrupted_body(module, family, 1))
    assert module.main() == 1
    assert signal.getsignal(signal.SIGTERM) is sentinel[0]
    reply_of(capsys)
