"""Device files started as files on this machine, with a fake root and fake network tools.

Two kinds of code live here and every block is marked:

- frozen contract: what gives a pin its meaning. Each block sits between
  ``# frozen-contract: begin <name>`` and ``# frozen-contract: end <name>``; a pin
  module holds the sha256 of every such segment, so changing one fails a pin test
  until that pin module is edited as well.
- adapter: where today's device files live and how they are started. Each block
  starts with ``# adapter: may change in Phases 4-7``.

The interpreter fake runs a device file as ``__main__`` and changes only the paths
that file itself builds with ``pathlib.Path`` or ``tempfile`` (``dir=``): an absolute
path that is ``/`` or lies under one of ``REMAP_PREFIXES`` is moved into the fake
root. The real standard library is never patched, so modules the file imports see
the real paths. No device, root or network is needed, on macOS or Linux.
"""
import json
from pathlib import Path
import shlex
import sys

from fone_testing.runtime.paths import AGENTS_ROOT


# adapter: may change in Phases 4-7
def device_file(name):
    """Where the device file ``name`` lives today; later phases retarget only this function."""
    return AGENTS_ROOT / name


# adapter: may change in Phases 4-7
class FakeRoot:
    """A directory standing in for ``/`` of the DUT."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        for directory in ('etc', 'proc', 'run/NetworkManager/system-connections', 'sys/class/net/wlan0',
                          'var/tmp'):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.root / 'sys/class/net/wlan0/carrier').write_text('1\n')

    def path(self, absolute):
        """The fake-root location of an absolute device path."""
        return self.root / str(absolute).lstrip('/')


# frozen-contract: begin remap-prefixes
REMAP_PREFIXES = ('/etc', '/proc', '/run', '/sys', '/var/tmp')
# frozen-contract: end remap-prefixes


# adapter: may change in Phases 4-7
INTERPRETER_FLAGS = ('-B', '-I', '-u', '-E', '-s')

BOOTSTRAP = r'''
import builtins
import inspect
import os
import pathlib
import sys
import tempfile
import types

ROOT = os.environ['FONE_FAKE_DUT_ROOT']


def remap(value):
    """An absolute path of the started file, moved into the fake root when it is a device path."""
    try:
        text = os.fspath(value)
    except TypeError:
        return value
    if not isinstance(text, str) or not text.startswith('/'):
        return value
    if text == ROOT or text.startswith(ROOT + '/'):
        return value
    if text == '/':
        return ROOT
    if any(text == prefix or text.startswith(prefix + '/') for prefix in PREFIXES):
        return ROOT + text
    return value


class _PathType(type):
    def __instancecheck__(cls, value):
        return isinstance(value, pathlib.Path)

    def __subclasscheck__(cls, value):
        return issubclass(value, pathlib.Path)

    def __getattr__(cls, name):
        return getattr(pathlib.Path, name)


class Path(metaclass=_PathType):
    def __new__(cls, *parts):
        return pathlib.Path(remap(pathlib.Path(*parts)))


def with_dir(function):
    signature = inspect.signature(function)

    def call(*args, **kwargs):
        bound = signature.bind_partial(*args, **kwargs)
        if bound.arguments.get('dir') is not None:
            bound.arguments['dir'] = remap(bound.arguments['dir'])
        return function(*bound.args, **bound.kwargs)
    return call


def proxy(module, **overrides):
    copy = types.ModuleType(module.__name__, module.__doc__)
    copy.__dict__.update({name: value for name, value in vars(module).items()
                          if name not in ('__name__', '__doc__', '__spec__', '__loader__')})
    copy.__dict__.update(overrides)
    return copy


def geteuid():
    # The sudo shim exports FONE_FAKE_SUDO=1; without it the file sees the real euid.
    return 0 if os.environ.get('FONE_FAKE_SUDO') == '1' else os.geteuid()


def main():
    args = sys.argv[1:]
    while args and args[0] in FLAGS:
        args.pop(0)
    if not args:
        print('interpreter fake: no script given', file=sys.stderr)
        return 2
    script = args[0]
    proxies = {
        'pathlib': proxy(pathlib, Path=Path),
        'tempfile': proxy(tempfile, **{name: with_dir(getattr(tempfile, name)) for name in
                                       ('mkdtemp', 'mkstemp', 'TemporaryDirectory', 'NamedTemporaryFile',
                                        'TemporaryFile')}),
        'os': proxy(os, geteuid=geteuid),
    }
    module = types.ModuleType('__main__')
    scope = module.__dict__
    real_import = builtins.__import__

    def scoped_import(name, globals=None, locals=None, fromlist=(), level=0):
        if globals is scope and level == 0 and name in proxies:
            return proxies[name]
        return real_import(name, globals, locals, fromlist, level)

    names = dict(vars(builtins))
    names['__import__'] = scoped_import
    scope.update(__file__=script, __builtins__=names, __cached__=None)
    sys.argv = list(args)
    sys.path[0] = os.path.dirname(os.path.abspath(script))
    sys.modules['__main__'] = module
    with open(script, 'rb') as stream:
        code = compile(stream.read(), script, 'exec', dont_inherit=True)
    exec(code, scope)
    return 0


raise SystemExit(main())
'''

INTERPRETER_SHIM = """#!/bin/sh
# Interpreter fake for framework pins: start the file with device paths under the fake root.
FONE_FAKE_DUT_ROOT={root}
export FONE_FAKE_DUT_ROOT
exec {python} -I -B {bootstrap} "$@"
"""


def write_interpreter(directory, fake_root):
    """Write an executable ``python3`` shim and its bootstrap into ``directory``; return the directory."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    root = Path(getattr(fake_root, 'root', fake_root)).resolve()
    bootstrap = directory / 'fone_fake_bootstrap.py'
    bootstrap.write_text('PREFIXES = ' + repr(REMAP_PREFIXES) + '\nFLAGS = ' + repr(INTERPRETER_FLAGS) + '\n'
                         + BOOTSTRAP)
    shim = directory / 'python3'
    shim.write_text(INTERPRETER_SHIM.format(root=shlex.quote(str(root)), python=shlex.quote(sys.executable),
                                            bootstrap=shlex.quote(str(bootstrap))))
    shim.chmod(0o755)
    return directory


# frozen-contract: begin network-tools
TOOL_PRELUDE = r'''import json
import os
from pathlib import Path
import sys

ROOT = Path(ROOT_TEXT)


def record(entry):
    with (ROOT / 'calls.jsonl').open('a') as stream:
        stream.write(json.dumps(entry) + '\n')


with (ROOT / 'pids.txt').open('a') as stream:
    stream.write(str(os.getpid()) + '\n')
argv = [Path(sys.argv[0]).name, *sys.argv[1:]]
'''

NMCLI = r'''
if argv[1:2] == ['--wait']:
    argv = [argv[0], *argv[3:]]
record(argv)
state_path = ROOT / 'nmcli-state.json'
state = json.loads(state_path.read_text())
call = argv[1:]
device = state['device']


def save():
    state_path.write_text(json.dumps(state))


def keyfile(text):
    """uuid, ssid bytes and bssid of a NetworkManager keyfile."""
    values = {}
    for line in text.splitlines():
        key, separator, value = line.partition('=')
        if separator:
            values.setdefault(key, value)
    ssid = bytes(int(part) for part in values['ssid'].split(';') if part)
    return values['uuid'], ssid.hex(), values['bssid']


if call[:2] == ['connection', 'load']:
    text = Path(call[2]).read_text()
    if state['canary'] and state['canary'] in text:
        record({'event': 'psk-seen', 'call': argv})
if state['fail'] and call[:2] == state['fail'].split():
    # A real nmcli can echo what it was given; the canary is printed bare on purpose.
    print('Error: ' + state['canary'])
    print('Error: ' + state['canary'], file=sys.stderr)
    record({'event': 'canary-printed', 'streams': ['stdout', 'stderr'], 'call': argv})
    raise SystemExit(4)
if call == ['-t', '-f', 'DEVICE,TYPE', 'device']:
    print(device + ':wifi')
elif call == ['-g', 'GENERAL.NM-MANAGED', 'device', 'show', device]:
    print('yes')
elif call == ['radio', 'wifi']:
    print(state['radio'])
elif call[:2] == ['radio', 'wifi'] and call[2:] in (['on'], ['off']):
    state['radio'] = 'enabled' if call[2] == 'on' else 'disabled'
    save()
elif call == ['-g', 'GENERAL.CON-UUID', 'device', 'show', device]:
    print(state['active'])
elif call == ['-g', 'GENERAL.AUTOCONNECT', 'device', 'show', device]:
    print(state['autoconnect'])
elif call[:4] == ['device', 'set', device, 'autoconnect'] and len(call) == 5:
    state['autoconnect'] = call[4]
    save()
elif call[:2] == ['connection', 'load'] and len(call) == 3:
    uuid, ssid, bssid = keyfile(text)
    state['profiles'][uuid] = {'ssid': ssid, 'bssid': bssid}
    save()
elif call[:3] == ['device', 'wifi', 'rescan']:
    pass
elif call[:9] == ['-t', '--escape', 'no', '-f', 'SSID-HEX,BSSID,CHAN', 'device', 'wifi', 'list', 'ifname']:
    for profile in state['profiles'].values():
        print(profile['ssid'] + ':' + profile['bssid'] + ':6')
elif call[:3] == ['connection', 'up', 'uuid'] and call[4:] == ['ifname', device]:
    state['active'] = call[3]
    save()
elif call == ['-g', 'UUID', 'connection', 'show']:
    known = [*state['loaded'], *state['profiles']]
    if state['previous'] != '--':
        known.append(state['previous'])
    print('\n'.join(known))
elif call[:3] == ['connection', 'delete', 'uuid'] and len(call) == 4:
    state['loaded'] = [uuid for uuid in state['loaded'] if uuid != call[3]]
    state['profiles'].pop(call[3], None)
    if state['active'] == call[3]:
        state['active'] = '--'
    save()
elif call == ['device', 'disconnect', device]:
    state['active'] = '--'
    save()
elif call == ['-g', 'GENERAL.STATE,GENERAL.REASON', 'device', 'show', device]:
    print('30 (disconnected)')
    print('0 (No reason given)')
else:
    print('unexpected nmcli call', file=sys.stderr)
    raise SystemExit(10)
'''

IP = r'''
record(argv)
if argv[1:] == ['-j', '-4', 'route', 'show', 'default']:
    print('[]')
elif argv[1:] == ['-j', '-4', 'address', 'show', 'dev', 'wlan0']:
    print('[{"addr_info":[{"local":"172.31.250.10"}]}]')
else:
    print('unexpected ip call', file=sys.stderr)
    raise SystemExit(10)
'''

SUCCEED = r'''
record(argv)
'''

NETWORK_TOOLS = {'nmcli': NMCLI, 'ip': IP, 'systemd-run': SUCCEED, 'systemctl': SUCCEED, 'ping': SUCCEED}


def write_network_tools(directory, fake_root, config):
    """Write the fake network tools into ``directory``, their state into the fake root; return the directory."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    root = Path(getattr(fake_root, 'root', fake_root)).resolve()
    config = {'device': 'wlan0', 'previous': '--', 'radio': 'enabled', 'autoconnect': 'yes', 'fail': None,
              'canary': None, 'loaded': [], **config}
    state = {**config, 'active': config['previous'], 'profiles': {}}
    (root / 'nmcli-state.json').write_text(json.dumps(state))
    for name, body in NETWORK_TOOLS.items():
        tool = directory / name
        tool.write_text('#!' + sys.executable + '\nROOT_TEXT = ' + repr(str(root)) + '\n' + TOOL_PRELUDE + body)
        tool.chmod(0o755)
    return directory
# frozen-contract: end network-tools


# adapter: may change in Phases 4-7
# Today's diagnostics stage text of a failed Wi-Fi scenario, by the step that failed.
WIFI_FAILURE_STAGES = {'connection 1: loading profile': 'load', 'connection 1: activation and DHCP': 'activation'}


# adapter: may change in Phases 4-7
def wifi_failure(output):
    """Where the one Wi-Fi scenario recorded in ``output`` failed: 'load', 'activation' or None.

    None means the scenario did not fail; a failure at a stage this table does not name
    is returned as the device's own stage text, so a pin shows it.
    """
    replies = sorted(Path(output).glob('wifi-*.json'))
    if len(replies) != 1:
        raise AssertionError(f'expected one Wi-Fi reply in {output}: {sorted(p.name for p in Path(output).iterdir())}')
    reply = json.loads(replies[0].read_text())
    if reply.get('status') != 'failed':
        return None
    stage = reply.get('diagnostics', {}).get('stage')
    return WIFI_FAILURE_STAGES.get(stage, stage)


# adapter: may change in Phases 4-7
def nmcli_calls(fake_root):
    """Every line of ``calls.jsonl``: argv lists (program name first) and event objects."""
    path = Path(getattr(fake_root, 'root', fake_root)) / 'calls.jsonl'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]
