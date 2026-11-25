"""The scenario runner end to end on a real ``sh``: delivery by hash in the same call, request on stdin.

The DUT is this machine (LocalShell); ``sudo`` is the frozen shim and ``python3`` the
interpreter fake, so a moved scenario file runs as the DUT would run it, without this
checkout on its import path. The remote directory contains a space so that a missing
quote of a guard parameter shows.
"""
import json
import shlex

import pytest

from fone_testing.platforms.linux.scenarios import scenario_file
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.device_root import FakeRoot, write_interpreter
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context, reported_text

# Not a profile token: the scenario refuses it before it touches the system.
TOKEN = 'not-a-token'
# The real scenario's envelope for that token.
INVALID_IDENTITY = {'status': 'failed', 'value': None, 'error': 'ValueError: Invalid profile scenario identity',
                    'diagnostics': {}, 'steps': []}


def command_steps(ctx, label):
    """The parameters of every ``Command <label>`` step recorded so far, in order."""
    recorded = reported_text(ctx)
    title = json.dumps('Command ' + label)
    return [json.loads(recorded[index + 1]) for index, text in enumerate(recorded[:-1]) if text == title]


def refused(ctx, *args, **options):
    """``(exit code, envelope)`` of a scenario run the real scenario fails: ``run`` raises it."""
    codes = []
    real_run = ctx.shell.run

    def recording(argv, label, **kwargs):
        response = real_run(argv, label, **kwargs)
        codes.append(response.returncode)
        return response
    ctx.shell.run = recording
    try:
        with pytest.raises(Failure) as failure:
            ctx.dut.scenarios.run(*args, **options)
    finally:
        del ctx.shell.run
    return codes[-1], failure.value.reply


def runner_context(tmp_path):
    """A local DUT with the sudo shim and the interpreter fake first on PATH."""
    fake_root = FakeRoot(tmp_path / 'root')
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    ctx = local_context(tmp_path / 'output', tmp_path / 'var tmp' / 'fone run', shims, interpreter)
    ctx.output.mkdir(parents=True, exist_ok=True)
    return ctx


def test_runner_delivers_and_starts_a_moved_scenario_file_on_a_real_shell(tmp_path):
    ctx = runner_context(tmp_path)

    def run():
        return refused(ctx, 'profiles', 'live', {'token': TOKEN, 'kind': 'Desktop'}, args=('create',),
                       label='scenario-tracer', timeout=60)

    # The request reached the scenario's stdin and the words its argv: it refused the identity.
    assert run() == (1, INVALID_IDENTITY)
    delivered = tmp_path / 'var tmp' / 'fone run' / 'scenarios' / 'profiles.py'
    assert delivered.read_bytes() == scenario_file('profiles').read_bytes()
    steps = command_steps(ctx, 'scenario-tracer')
    # Run (absent: 97), upload, run again, all under the one label.
    assert [step['command'] for step in steps] == ['profiles.py live create', shlex.join(['upload', str(delivered)]),
                                                   'profiles.py live create']
    for step in (steps[0], steps[2]):
        assert step['via'] == 'local sh, sudo, delivery check, python3'
    assert steps[1]['via'] == 'local sh, verified rename'

    # The file verifies now: one call, nothing uploaded.
    assert run() == (1, INVALID_IDENTITY)
    assert [step['command'] for step in command_steps(ctx, 'scenario-tracer')[3:]] == ['profiles.py live create']
    assert sorted(path.name for path in delivered.parent.iterdir()) == ['profiles.py']

    # The request is never logged, attached or stored on the host.
    assert not [path for path in ctx.output.rglob('*') if path.is_file() and TOKEN in path.read_text(errors='replace')]
    assert not [text for text in reported_text(ctx) if TOKEN in text]


def test_a_file_removed_between_two_calls_is_delivered_again(tmp_path):
    # The host keeps no record of a delivery: what the DUT lost is delivered by the next call.
    ctx = runner_context(tmp_path)
    delivered = tmp_path / 'var tmp' / 'fone run' / 'scenarios' / 'profiles.py'

    def run():
        before = len(command_steps(ctx, 'scenario-heal'))
        reply = refused(ctx, 'profiles', 'live', {'token': TOKEN, 'kind': 'Desktop'}, args=('create',),
                        label='scenario-heal', timeout=60)
        return reply, [step['command'] for step in command_steps(ctx, 'scenario-heal')[before:]]

    delivery = ['profiles.py live create', shlex.join(['upload', str(delivered)]), 'profiles.py live create']
    first, steps = run()
    assert steps == delivery
    assert run() == (first, ['profiles.py live create'])
    delivered.unlink()
    assert run() == (first, delivery)
    assert delivered.read_bytes() == scenario_file('profiles').read_bytes()


def test_a_stale_sibling_is_delivered_again_with_its_scenario(tmp_path):
    ctx = runner_context(tmp_path)
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'

    def run():
        before = len(command_steps(ctx, 'scenario-heal'))
        reply = refused(ctx, 'user_update', 'preflight', {'token': TOKEN, 'kind': 'Desktop'},
                        label='scenario-heal', timeout=60)
        return reply, [step['command'] for step in command_steps(ctx, 'scenario-heal')[before:]]

    # The whole closure, the scenario first, every time any of it fails the check.
    delivery = ['user_update.py preflight',
                *(shlex.join(['upload', str(directory / name)])
                  for name in ('user_update.py', 'profiles.py', '_profile_volume.py')),
                'user_update.py preflight']
    first, steps = run()
    # The sibling ran: its identity check refused the request.
    assert first == (1, INVALID_IDENTITY)
    assert steps == delivery
    (directory / 'profiles.py').write_text('# the sibling of an earlier delivery\n')
    assert run() == (first, delivery)
    assert (directory / 'profiles.py').read_bytes() == scenario_file('profiles').read_bytes()
    assert run() == (first, ['user_update.py preflight'])
    # An action the session does not know is refused before its request is used.
    assert refused(ctx, 'user_update', 'bogus', {'token': TOKEN}, label='scenario-heal', timeout=60) == (
        2, {**INVALID_IDENTITY, 'error': 'Unexpected user update arguments', 'error_code': 'refused'})
