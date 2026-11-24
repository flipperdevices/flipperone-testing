"""The scenario runner end to end on a real ``sh``: delivery by hash in the same call, request on stdin.

The DUT is this machine (LocalShell); ``sudo`` is the frozen shim and ``python3`` the
interpreter fake, so a moved scenario file runs as the DUT would run it, without this
checkout on its import path. The remote directory contains a space so that a missing
quote of a guard parameter shows.
"""
import json
import shlex

from fone_testing.platforms.linux.scenarios import scenario_file
from tests.framework.fakes.device_root import FakeRoot, write_interpreter
from tests.framework.fakes.frozen.sudo_shim import write_shims
from tests.framework.fakes.local_dut import local_context, reported_text

# Not a profile token: the scenario refuses it before it touches the system.
TOKEN = 'not-a-token'


def command_steps(ctx, label):
    """The parameters of every ``Command <label>`` step recorded so far, in order."""
    recorded = reported_text(ctx)
    title = json.dumps('Command ' + label)
    return [json.loads(recorded[index + 1]) for index, text in enumerate(recorded[:-1]) if text == title]


def test_runner_delivers_and_starts_a_moved_scenario_file_on_a_real_shell(tmp_path):
    fake_root = FakeRoot(tmp_path / 'root')
    shims = write_shims(tmp_path / 'shims')
    interpreter = write_interpreter(tmp_path / 'interpreter', fake_root)
    ctx = local_context(tmp_path / 'output', tmp_path / 'var tmp' / 'fone run', shims, interpreter)
    ctx.output.mkdir(parents=True, exist_ok=True)

    def run():
        return ctx.dut.scenarios.run('profiles', 'live', {'token': TOKEN, 'kind': 'Desktop'}, args=('create',),
                                     label='scenario-tracer', timeout=60)

    # The request reached the scenario's stdin and the words its argv: it refused the identity.
    assert run() == (1, {'status': 'failed', 'error': 'ValueError: Invalid profile scenario identity'})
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
    assert run() == (1, {'status': 'failed', 'error': 'ValueError: Invalid profile scenario identity'})
    assert [step['command'] for step in command_steps(ctx, 'scenario-tracer')[3:]] == ['profiles.py live create']
    assert sorted(path.name for path in delivered.parent.iterdir()) == ['profiles.py']

    # The request is never logged, attached or stored on the host.
    assert not [path for path in ctx.output.rglob('*') if path.is_file() and TOKEN in path.read_text(errors='replace')]
    assert not [text for text in reported_text(ctx) if TOKEN in text]
