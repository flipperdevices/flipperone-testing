"""Every scenario file starts standalone and answers a refusal with one reply envelope.

ROADMAP SC2's isolated start (``python3 -I -B``, D-05) means the semantics of the frozen
pins' interpreter fake (``write_interpreter``): the file and its declared siblings are
copied into an empty directory, the script directory comes first on ``sys.path`` as for
``python3 -B <file>`` on the DUT, and neither the host's site-packages nor this checkout is
visible (PYTHONPATH unset, ``-I -S`` on the fake's bootstrap). The literal ``-I`` flag is not
it: CPython's ``-I`` implies ``-P`` since 3.11, which drops the script's directory from
``sys.path``, so no declared sibling could be imported.

The environment holds PATH only, and PATH holds only the interpreter fake: a scenario that
reached for a tool of this machine would fail instead of running it.
"""
import ast
import os
from pathlib import Path
import shutil
import signal
import subprocess

import pytest

from fone_testing.platforms.linux.scenarios import ENVELOPE_KEYS, closure, scenario_reply
from fone_testing.platforms.linux.tools import Iperf3, Memtester, StressNg
from fone_testing.platforms.linux.workloads import command_plan
from fone_testing.reporting.evidence.redaction import SENSITIVE_KEY
from fone_testing.runtime.paths import SCENARIOS_ROOT
from tests.framework.fakes.device_root import FakeRoot, write_interpreter

# One known action of every scenario file, with its extra words. Session files keep their
# action word (D-02); a single-scenario file runs as ``<file>.py run``.
ACTIONS = {
    'wifi': ('join',),
    'network_link': ('observe',),
    'profiles': ('live', 'create'),
    'user_update': ('preflight',),
    'health': ('baseline',),
    'storage': ('ufs',),
    'kselftest': ('run',),
    'launcher': ('launch', 'cpu'),
    'media_playback': ('menu',),
    'mcu_interconnect': ('exchange',),
    **{stem: ('run',) for stem in ('apps_lifecycle', 'apps_remove', 'apps_unknown', 'flipctl_frame', 'flipctl_ipc',
                                   'linux_update', 'mediabox_service', 'profile_tools_lifecycle')},
}
# A refusal or a failure ends well within this on any machine.
START_SECONDS = 30


def scenario_stems(directory):
    """The scenario files of ``directory`` the host can start: every ``*.py`` not starting with ``_``."""
    return sorted(path.stem for path in Path(directory).glob('*.py') if not path.name.startswith('_'))


def test_every_scenario_file_has_a_known_action():
    assert scenario_stems(SCENARIOS_ROOT) == sorted(ACTIONS)


def test_a_new_scenario_file_without_a_known_action_is_found(tmp_path):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    (tmp_path / 'zz_probe.py').write_text('', encoding='utf-8')
    assert sorted(set(scenario_stems(tmp_path)) - set(ACTIONS)) == ['zz_probe']


def start(tmp_path, stem, words):
    """``(exit code, stdout, stderr)`` of scenario ``stem`` started standalone with ``words`` and an empty stdin."""
    directory = tmp_path / 'scenarios'
    directory.mkdir()
    for path in closure(stem):
        shutil.copyfile(path, directory / path.name)
    interpreter = write_interpreter(tmp_path / 'interpreter', FakeRoot(tmp_path / 'root'))
    process = subprocess.Popen([str(interpreter / 'python3'), '-B', str(directory / (stem + '.py')), *words],
                               cwd=directory, env={'PATH': str(interpreter)}, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=START_SECONDS)
    finally:
        if process.poll() is None:
            # Still the leader of its own session, so the group is this scenario's.
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    return process.returncode, stdout, stderr


def keys(value):
    """Every key of a decoded JSON value, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)


@pytest.mark.parametrize('known', [False, True], ids=['unknown-action', 'known-action'])
@pytest.mark.parametrize('stem', scenario_stems(SCENARIOS_ROOT))
def test_a_standalone_start_replies_with_one_envelope(tmp_path, stem, known):
    words = ACTIONS[stem] if known else ('no-such-action',)
    code, stdout, stderr = start(tmp_path, stem, words)
    text = stderr.decode(errors='replace')
    assert 'Traceback' not in text, text
    assert code in (1, 2), (code, stdout, text)
    envelope = scenario_reply(stdout, code, stem)
    assert envelope['status'] == 'failed'
    if not known:
        assert code == 2 and envelope['error_code'] == 'refused'
    # Neither the envelope nor its diagnostics name a field like a credential.
    assert set(envelope) <= {*ENVELOPE_KEYS, 'error_code'}
    assert [key for key in (*envelope, *keys(envelope['diagnostics'])) if SENSITIVE_KEY.search(key)] == []


DIAGNOSTICS = ('diagnostics', 'fone_diagnostics')


def _names_diagnostics(node):
    """True for ``diagnostics``, ``x.diagnostics``, ``x['diagnostics']`` and their ``fone_`` forms."""
    if isinstance(node, ast.Name):
        return node.id in DIAGNOSTICS
    if isinstance(node, ast.Attribute):
        return node.attr in DIAGNOSTICS
    return (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and node.slice.value in DIAGNOSTICS)


def diagnostics_keys(directory):
    """``{key: ['file:line', ...]}`` of every constant string key the scenario files of ``directory`` put into diagnostics.

    A diagnostics dict is a dict literal assigned to ``diagnostics`` or ``fone_diagnostics``
    (a name, an attribute or a subscript), the value of such a key in a dict literal or a
    call, an argument of a local function or class whose parameter has that name, or a
    dict literal or keyword given to its ``update``; a key is also one stored into it by
    subscript. The keys of dict literals nested inside count too.
    """
    found = {}
    for path in sorted(Path(directory).glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        parameters = {node.name: [argument.arg for argument in node.args.args] for node in ast.walk(tree)
                      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        parameters.update({node.name: [argument.arg for argument in item.args.args[1:]] for node in ast.walk(tree)
                           if isinstance(node, ast.ClassDef) for item in node.body
                           if isinstance(item, ast.FunctionDef) and item.name == '__init__'})
        dicts, named = [], []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if any(_names_diagnostics(target) for target in node.targets):
                    dicts.append(node.value)
                named += [target.slice for target in node.targets
                          if isinstance(target, ast.Subscript) and _names_diagnostics(target.value)]
            elif isinstance(node, ast.Dict):
                dicts += [value for key, value in zip(node.keys, node.values)
                          if isinstance(key, ast.Constant) and key.value in DIAGNOSTICS]
            elif isinstance(node, ast.Call):
                function = node.func
                callee = function.id if isinstance(function, ast.Name) else getattr(function, 'attr', None)
                dicts += [keyword.value for keyword in node.keywords if keyword.arg in DIAGNOSTICS]
                dicts += [argument for argument, name in zip(node.args, parameters.get(callee, ()))
                          if name in DIAGNOSTICS]
                if isinstance(function, ast.Attribute) and callee == 'update' and _names_diagnostics(function.value):
                    dicts += node.args
                    for keyword in node.keywords:
                        if keyword.arg:
                            found.setdefault(keyword.arg, []).append(f'{path.name}:{keyword.value.lineno}')
        named += [key for value in dicts if isinstance(value, ast.Dict) for nested in ast.walk(value)
                  if isinstance(nested, ast.Dict) for key in nested.keys]
        for key in named:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                found.setdefault(key.value, []).append(f'{path.name}:{key.lineno}')
    return found


def sensitive(names):
    return sorted(name for name in names if SENSITIVE_KEY.search(name))


def test_no_diagnostics_key_a_scenario_writes_reads_as_a_credential():
    found = diagnostics_keys(SCENARIOS_ROOT)
    # The scan sees the keys every family writes: Wi-Fi, the stage lease, the panel cleanup.
    assert {'stage', 'completed_connections', 'scans', 'device_state', 'scan', 'lease', 'cleanup_error',
            'owned_hosted_pids', 'panel_lifecycle'} <= set(found)
    assert sensitive(found) == []


def test_the_diagnostics_scan_finds_a_credential_key(tmp_path):
    for path in SCENARIOS_ROOT.glob('*.py'):
        shutil.copyfile(path, tmp_path / path.name)
    wifi = tmp_path / 'wifi.py'
    source = wifi.read_text(encoding='utf-8')
    before = "diagnostics = {'stage': stage,"
    assert source.count(before) == 1
    wifi.write_text(source.replace(before, "diagnostics = {'psk': None, 'stage': stage,"), encoding='utf-8')
    found = diagnostics_keys(tmp_path)
    assert sensitive(found) == ['psk'] and [place.split(':')[0] for place in found['psk']] == ['wifi.py']


def _literal(path, name):
    """The literal a module assigns to ``name`` at its top level, read from source."""
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name
                                                for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'{path.name} assigns no {name}')


def test_no_plan_or_command_key_reads_as_a_credential():
    plan = {**command_plan([StressNg().cpu(120), StressNg().vm(), Memtester().check(), Iperf3().server('10.0.2.10')],
                           budget=60, host_verdict='memtester'), 'output': '/var/tmp/fone-unit/results'}
    launcher = SCENARIOS_ROOT / 'launcher.py'
    names = {*plan, *(key for command in plan['commands'] for key in command), *_literal(launcher, 'PLAN_KEYS'),
             *_literal(launcher, 'COMMAND_KEYS')}
    assert {'argv', 'env', 'commands', 'host_verdict'} <= names
    assert sensitive(names) == []
