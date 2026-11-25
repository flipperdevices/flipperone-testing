"""Device files started as files on this machine, with a fake root and fake network tools.

Everything here is adapter code: where today's device files live and how they are
started. Each block starts with ``# adapter: may change in Phases 4-7``. The remapped
prefixes and the fake network tools are frozen contract in
tests/framework/fakes/frozen/standalone.py and network_tools.py.

The interpreter fake runs a device file as ``__main__`` and changes only the paths
that file, or a module it loads from its own directory (a delivered sibling), builds with
``pathlib.Path`` or ``tempfile`` (``dir=``): an absolute path that is ``/`` or lies under
one of ``REMAP_PREFIXES`` is moved into the fake root. Within those modules only,
``os.geteuid`` follows the sudo shim and ``shutil.disk_usage`` reports at least 64 GiB
free, so this machine's free space cannot fail a pin. Only the import hook is replaced:
the standard library modules themselves are not patched, and other modules see the real
paths. No device, root or network is needed, on macOS or Linux.
"""
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import sys
from types import SimpleNamespace

from fone_testing.platforms.linux.scenarios import closure
from fone_testing.runtime.paths import AGENTS_ROOT, SCENARIOS_ROOT
from tests.framework.fakes.frozen.standalone import REMAP_PREFIXES
from tests.framework.fakes.scenario_shell import split_guarded


# adapter: may change in Phases 4-7
def device_file(name):
    """Where the device file ``name`` lives today: scenarios/, or agents/linux/ for a source-sent program."""
    # D-07: the pins' workloads.py is the logical name of the launcher closure (launcher.py, _watchdog.py);
    # Phase 7 D-04: product_features.py names the mediabox scenario's closure (mediabox_service.py, _panel.py),
    # profile_features.py the profile lifecycle's (profile_tools_lifecycle.py, _profile_volume.py).
    name = {'workloads.py': 'launcher.py', 'product_features.py': 'mediabox_service.py',
            'profile_features.py': 'profile_tools_lifecycle.py'}.get(name, name)
    scenario = SCENARIOS_ROOT / name
    return scenario if scenario.exists() else AGENTS_ROOT / name


# adapter: may change in Phases 4-7
def device_closure(name):
    """The files deployed with device file ``name`` when it runs as a file: itself first, then its siblings.

    A scenario file brings the siblings the host module declares; only these may be imported
    beside the standard library. A program in agents/linux/ is deployed alone.
    """
    path = device_file(name)
    return closure(path.stem) if path.parent == SCENARIOS_ROOT else (path,)



# adapter: may change in Phases 4-7
class _Delivered(Exception):
    """The host has delivered its files and is about to run one; the delivery check stops here."""


# adapter: may change in Phases 4-7
class _DeliveryShell:
    """A DUT transport that keeps every file the host uploads and runs nothing."""

    def __init__(self):
        self.files = {}

    def upload(self, path, contents, label):
        self.files[PurePosixPath(path).name] = bytes(contents)

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        guarded = split_guarded(argv)
        if guarded is not None:
            # The scenario guard: 97 until every listed file has been delivered, then the launch.
            if not all(name in self.files for name in guarded.checks):
                return SimpleNamespace(returncode=97, stdout=b'', stderr=b'')
            raise _Delivered(label)
        if list(argv[:2]) == ['rm', '-f']:
            return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')
        raise _Delivered(label)

    def script(self, source, label, timeout=60, input=None, check=True):
        raise _Delivered(label)


# adapter: may change in Phases 4-7
def delivered_files(name, work):
    """``{path: bytes}`` the real host code delivers to the DUT to run device file ``name``.

    The host's own delivery runs (a cpu launch delivering the launcher closure, the scenario
    runner delivering the Wi-Fi, product or profile scenario) against a transport that keeps
    the files and stops at the first command that would run them. The Wi-Fi client adds its
    passphrase to the context's secrets, so they are a list.
    """
    from fone_testing.domains.applications.operations import Applications
    from fone_testing.domains.networking.wifi.client import WifiClient
    from fone_testing.domains.profiles.operations import Profiles
    from fone_testing.infrastructure.equipment.mikrotik import MikroTik
    from fone_testing.platforms.linux.scenarios import Scenarios
    from fone_testing.platforms.linux.tools import StressNg, Tools
    from fone_testing.platforms.linux.workloads import Workloads
    from tests.framework.fakes.wifi import FakeBroker

    work = Path(work)
    shell = _DeliveryShell()
    tools = work / 'tools'
    (tools / 'bin').mkdir(parents=True, exist_ok=True)
    (tools / 'bin' / 'stress-ng').write_text('#!/bin/sh\n')
    # The host digests the bundle's checksum list for its bundle check.
    (tools / 'SHA256SUMS').write_text(hashlib.sha256(b'#!/bin/sh\n').hexdigest() + '  bin/stress-ng\n')
    ctx = SimpleNamespace(remote='/var/tmp/fone-delivery-check', reporting=None, shell=shell, output=work,
                          run_id='delivery-check', remote_created=False, remaining=lambda cap: cap,
                          args=SimpleNamespace(tools_dir=str(tools)), secrets=[])
    ctx.dut = SimpleNamespace(tools=Tools(ctx), scenarios=Scenarios(ctx))
    try:
        if name == 'workloads.py':
            # A launch stage: the delivery check answers 97 until the launcher closure is uploaded.
            Workloads(ctx)._stage('cpu', commands=[StressNg().cpu(5)], timeout=45)
        elif name == 'wifi.py':
            with MikroTik(FakeBroker()) as router:
                ap = router.create('DeliveryCheck', band='2ghz', security='wpa2', passphrase='DeliveryCheck1')
                WifiClient(ctx).connect(ap)
        elif name == 'product_features.py':
            # The logical name's scenario: the mediabox call delivers mediabox_service.py and _panel.py.
            Applications(ctx).observe('mediabox')
        elif name == 'profile_features.py':
            # The logical name's scenario: profile-lifecycle delivers profile_tools_lifecycle.py and _profile_volume.py.
            Profiles(ctx).observe('profile-lifecycle')
        else:
            raise ValueError('no known delivery for ' + name)
    except _Delivered:
        return shell.files
    raise AssertionError('the host delivered ' + name + ' without running it: ' + str(sorted(shell.files)))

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


# adapter: may change in Phases 4-7
INTERPRETER_FLAGS = ('-B', '-I', '-u', '-E', '-s')

BOOTSTRAP = r'''
import builtins
import inspect
import os
import pathlib
import shutil
import sys
import tempfile
import types

ROOT = os.environ['FONE_FAKE_DUT_ROOT']
AMPLE_FREE_BYTES = 64 * 1024 ** 3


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


def disk_usage(path):
    # The DUT has the scratch space a scenario checks for; this machine's free space is not under test
    # (a sparse image needs little of it), so a small tmpfs or a full disk cannot fail a pin.
    usage = shutil.disk_usage(path)
    return type(usage)(usage.total, usage.used, max(usage.free, AMPLE_FREE_BYTES))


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
        'shutil': proxy(shutil, disk_usage=disk_usage),
    }
    module = types.ModuleType('__main__')
    scope = module.__dict__
    real_import = builtins.__import__
    directory = os.path.dirname(os.path.abspath(script))

    def scenario_module(globals):
        # The started file, or any module it loads from its own directory (a delivered sibling).
        if globals is scope:
            return True
        source = (globals or {}).get('__file__')
        return isinstance(source, str) and os.path.dirname(os.path.abspath(source)) == directory

    def scoped_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name in proxies and scenario_module(globals):
            return proxies[name]
        return real_import(name, globals, locals, fromlist, level)

    # Installed process-wide, so imports inside sibling modules pass through it too; the
    # standard library itself still gets the real modules.
    builtins.__import__ = scoped_import
    scope.update(__file__=script, __builtins__=builtins, __cached__=None)
    sys.argv = list(args)
    sys.path[0] = directory
    sys.modules['__main__'] = module
    with open(script, 'rb') as stream:
        code = compile(stream.read(), script, 'exec', dont_inherit=True)
    exec(code, scope)
    return 0


raise SystemExit(main())
'''

# -I drops PYTHONPATH, the user site and the script directory; -S also drops site-packages,
# where the editable install of this checkout would otherwise make fone_testing importable.
INTERPRETER_SHIM = """#!/bin/sh
# Interpreter fake for framework pins: start the file with device paths under the fake root.
FONE_FAKE_DUT_ROOT={root}
export FONE_FAKE_DUT_ROOT
exec {python} -I -S -B {bootstrap} "$@"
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
