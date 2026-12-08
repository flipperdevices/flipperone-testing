"""The live profile agent on a fake DUT: its real guards, mount handling and cleanup.

No real mount, btrfs or product tool runs here. The fake ``mount`` moves a prepared
top-level volume under the mountpoint, so anything that deleted below a mountpoint
would delete the fake product filesystem and fail these tests.
"""
import importlib.util
import inspect
import io
import json
import os
from pathlib import Path
import re
import shutil
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.infrastructure.builds import candidates
from fone_testing.infrastructure.builds import profile_stock as media_stock
from tests.product.profiles.session import ProfileScenario
from fone_testing.platforms.linux.profiles import Profiles
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.paths import LINUX_REMOTE_ROOT


TOKEN, OTHER_TOKEN = 'a' * 32, 'b' * 32
CLONE = '@Minimal_FoTest_' + TOKEN
FSUUID = '11111111-2222-3333-4444-555555555555'
STOCK = '@stock-snapshots/@Minimal_1299_stock'
OWN_SNAPSHOT = '@snapshots/' + CLONE + '_20261110_fone-' + TOKEN
# Everything that changes the product; a refusal must come before any of them.
WRITERS = {'create-profile', 'create-snapshot', 'delete-profile', 'delete-snapshot', 'hostnamectl', 'sync'}
SLOW_TOOLS = {'create-profile', 'create-snapshot', 'delete-profile', 'delete-snapshot', 'sync'}


def load_agent():
    """A private copy of the delivered file, so module state never leaks between tests."""
    spec = importlib.util.spec_from_file_location('tests.product.profiles._live_probe', Path(__file__).parents[2] / 'product/profiles/live_agent.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    io_spec = importlib.util.spec_from_file_location('fone_testing.platforms.linux.remote._profile_io', LINUX_REMOTE_ROOT / 'profiles.py')
    module.device = importlib.util.module_from_spec(io_spec)
    io_spec.loader.exec_module(module.device)
    return module


def tree(root):
    """Every path below ``root`` with its content."""
    return {str(path.relative_to(root)): (os.readlink(path) if path.is_symlink()
                                          else path.read_bytes() if path.is_file() else None)
            for path in sorted(root.rglob('*'))}


def write_root(path, *, hostname, origin=None):
    for folder in ('etc/systemd/system', 'usr/lib/systemd', 'usr/lib/modules/7.3'):
        (path / folder).mkdir(parents=True)
    (path / 'etc/os-release').write_text('NAME="Flipper OS"\nBUILD_ID="1299"\n')
    (path / 'etc/hostname').write_text(hostname + '\n')
    (path / 'etc/machine-id').write_text('c' * 32 + '\n')
    (path / 'etc/fstab').write_text('UUID=' + FSUUID + ' / btrfs defaults 0 0\n')
    if origin:
        (path / 'etc/profile_origin').write_text('origin_stock_name=' + origin + '\n')
    (path / 'etc/systemd/system/default.target').symlink_to('/usr/lib/systemd/system/multi-user.target')
    (path / 'usr/lib/systemd/systemd').write_bytes(b'systemd')
    (path / 'usr/lib/modules/7.3/vmlinuz').write_bytes(b'kernel')
    (path / 'usr/lib/modules/7.3/initrd').write_bytes(b'initrd')


def boot_entry(name):
    return ('title ' + name + '\nversion 7.3\noptions root=UUID=' + FSUUID + ' rootflags=subvol=' + name + '\n'
            'linux /' + name + '/usr/lib/modules/7.3/vmlinuz\ninitrd /' + name + '/usr/lib/modules/7.3/initrd\n')


class Dut:
    """The commands and filesystem of a device, as far as the agent can observe them."""

    def __init__(self, agent, tmp_path):
        self.agent = agent
        self.volume = tmp_path / 'volume'  # the top-level volume while it is not mounted
        self.run = tmp_path / 'run'
        self.mountinfo = tmp_path / 'mountinfo'
        self.top = None                    # where the agent has it mounted
        self.booted, self.boots = '@Desktop', 1
        self.fstype, self.fsuuid, self.euid, self.shared_namespace = 'btrfs', FSUUID, 0, False
        self.hostname = 'flipper'
        self.missing_tools = set()
        self.mount, self.umount = 'ok', 'ok'
        self.faults = {}                   # tool -> replacement behaviour
        self.calls, self.modes, self.at_umount = [], [], None
        self.subvolumes, self.next_id = {}, 256
        self.run.mkdir()
        self.mountinfo.write_text('25 1 0:23 / / rw,relatime shared:1 - btrfs /dev/mmcblk0p3 rw\n')
        for name in ('@Desktop', '@Minimal'):
            write_root(self.volume / '@stock-snapshots' / (name + '_1299_stock'), hostname='flipper')
            self.register('@stock-snapshots/' + name + '_1299_stock', readonly=True)
            write_root(self.volume / name, hostname='flipper', origin=name + '_1299_stock')
            self.register(name, parent='@stock-snapshots/' + name + '_1299_stock')
            self.entry(name).parent.mkdir(parents=True, exist_ok=True)
            self.entry(name).write_text(boot_entry(name))
        (self.volume / '@snapshots').mkdir()
        self.register('@snapshots')

    # The filesystem.
    def here(self):
        return self.top or self.volume

    def entry(self, name):
        return self.here() / 'boot/loader/entries' / (name.lstrip('@') + '.conf')

    def register(self, path, *, parent=None, readonly=False):
        self.subvolumes[path] = {'UUID': 'uuid-%d' % self.next_id, 'Subvolume ID': str(self.next_id),
                                 'Parent UUID': self.subvolumes[parent]['UUID'] if parent else '-',
                                 'ro': readonly}
        self.next_id += 1

    def copy(self, source, path, *, readonly=False):
        shutil.copytree(self.here() / source, self.here() / path, symlinks=True)
        self.register(path, parent=source, readonly=readonly)

    def remove(self, path):
        shutil.rmtree(self.here() / path)
        del self.subvolumes[path]

    def boot(self, name):
        assert self.top is None
        self.booted, self.boots = name, self.boots + 1

    def settled(self):
        """Nothing of ours is mounted and no mountpoint is left behind."""
        return self.top is None and not list(self.run.iterdir()) and str(self.run) not in self.mountinfo.read_text()

    # The commands.
    def run_command(self, argv, *, timeout=20, check=True, reserved=False):
        self.calls.append({'argv': list(argv), 'timeout': timeout, 'reserved': reserved})
        code, out, err = self.faults.get(argv[0], getattr(self, 'tool_' + argv[0].replace('-', '_')))(argv)
        if check and code:
            raise RuntimeError(f'{argv[0]} exited {code}: {(out + err).strip()}')
        return {'returncode': code, 'stdout': out, 'stderr': err}

    def tools(self, since=0):
        return [call['argv'][0] for call in self.calls[since:]]

    def changes(self, since=0):
        """The tools that were asked to change the product."""
        return {call['argv'][0] for call in self.calls[since:]
                if call['argv'][0] in WRITERS and call['argv'][1:] != ['--help']}

    def tool_findmnt(self, argv):
        root = {'source': '/dev/mmcblk0p3[/' + self.booted + ']', 'fstype': self.fstype,
                'fsroot': '/' + self.booted, 'uuid': self.fsuuid}
        assert argv[:3] == ['findmnt', '-J', '-o'] and argv[4:] == ['/']
        return 0, json.dumps({'filesystems': [{key.lower(): root[key.lower()] for key in argv[3].split(',')}]}), ''

    def tool_systemctl(self, argv):
        replies = {'show': 'd%031d' % self.boots, 'get-default': 'multi-user.target', '--failed': '',
                   'is-active': 'active', 'is-system-running': 'running'}
        return 0, replies[argv[1]] + '\n', ''

    def tool_hostname(self, argv):
        return 0, self.hostname + '\n', ''

    def tool_mount(self, argv):
        options, device, directory = argv[4], argv[5], Path(argv[6])
        assert argv[:4] == ['mount', '-t', 'btrfs', '-o'] and options.endswith(',subvolid=5')
        assert device == 'UUID=' + self.fsuuid and directory.parent == self.run and not list(directory.iterdir())
        self.modes.append(options.split(',')[0])
        if self.mount == 'refused':
            return 32, '', 'mount: ' + str(directory) + ': wrong fs type, bad option, bad superblock.\n'
        for child in list(self.volume.iterdir()):
            child.rename(directory / child.name)
        with self.mountinfo.open('a') as stream:
            stream.write('99 25 0:23 / ' + str(directory) + ' rw,relatime - btrfs /dev/mmcblk0p3 rw\n')
        self.top = directory
        self.agent.device.ROOT = directory / self.booted
        if self.mount == 'late':
            raise RuntimeError('mount timed out after 20.0 s: ')
        return 0, '', ''

    def tool_umount(self, argv):
        directory = Path(argv[1])
        assert directory == self.top
        self.at_umount = tree(directory)
        if self.umount in ('ok', 'lazy'):
            for child in list(directory.iterdir()):
                child.rename(self.volume / child.name)
            self.mountinfo.write_text(''.join(line for line in self.mountinfo.read_text().splitlines(True)
                                              if str(directory) not in line))
            self.top = None
        return (0, '', '') if self.umount in ('ok', 'lying') else (32, '', 'umount: ' + argv[1] + ': target is busy.\n')

    def tool_btrfs(self, argv):
        if argv[1:3] == ['subvolume', 'list']:
            assert argv[3:] == ['-u', str(self.top)]
            return 0, ''.join('ID %s gen 9 top level 5 uuid %s path %s\n' % (row['Subvolume ID'], row['UUID'], path)
                              for path, row in self.subvolumes.items()), ''
        path = str(Path(argv[3]).relative_to(self.top))
        if path not in self.subvolumes:
            return 1, '', 'ERROR: Not a Btrfs subvolume: ' + argv[3] + '\n'
        row = self.subvolumes[path]
        if argv[1:3] == ['subvolume', 'show']:
            return 0, path + '\n' + ''.join('\t%s: \t\t%s\n' % (key, row[key])
                                            for key in ('UUID', 'Parent UUID', 'Subvolume ID')), ''
        assert argv[1:3] == ['property', 'get'] and argv[4:] == ['ro']
        return 0, 'ro=' + str(row['ro']).lower() + '\n', ''

    def tool_create_profile(self, argv):
        assert argv[1] == '-y'
        source, name = argv[-2:]
        if (self.top / name).exists():
            assert argv[2] == '--no-keep', 'A replaced profile would be kept as ' + name + '_old_<ts>'
            self.remove(name)
        self.copy(source, name)
        (self.top / name / 'etc/machine-id').write_text('uninitialized\n')
        self.entry(name).write_text(boot_entry(name))
        return 0, "Profile '" + name + "' created from '" + source + "' (writable)\n", ''

    def tool_create_snapshot(self, argv):
        if argv[1:] == ['--help']:
            return 0, 'Usage: create-snapshot [-y] [-p|--profile <@profile>] [<label>]\n', ''
        assert argv[1:3] == ['-y', '--profile']
        self.copy(argv[3], '@snapshots/' + argv[3] + '_20261110_' + argv[4], readonly=True)
        return 0, '', ''

    def tool_delete_profile(self, argv):
        assert argv[1] == '-y'
        self.remove(argv[2])
        self.entry(argv[2]).unlink(missing_ok=True)
        return 0, '', ''

    def tool_delete_snapshot(self, argv):
        assert argv[1] == '-y'
        self.remove(argv[2])
        return 0, '', ''

    def tool_hostnamectl(self, argv):
        assert argv[1] == 'set-hostname'
        self.hostname = argv[2]
        (self.agent.device.ROOT / 'etc/hostname').write_text(argv[2] + '\n')
        return 0, '', ''

    def tool_sync(self, argv):
        return 0, '', ''

    def tool_list_profiles(self, argv):
        return 0, 'NAME  TYPE  ID\n@Desktop  <- booted  profile  256\n', ''

    def live(self, action, request):
        return json.loads(json.dumps(self.agent.live(action, request)))


@pytest.fixture
def dut(monkeypatch, tmp_path):
    agent = load_agent()
    dut = Dut(agent, tmp_path)
    real_path, real_readlink = agent.Path, os.readlink

    def path(*args):
        # The only absolute product paths the agent reads outside its own mount.
        if args == ('/proc/sys/kernel/random/boot_id',):
            (tmp_path / 'boot_id').write_text('boot-%d\n' % dut.boots)
            return tmp_path / 'boot_id'
        if args == ('/etc/hostname',):
            return dut.here() / dut.booted / 'etc/hostname'
        if args == ('/boot/loader/entries',):
            return dut.here() / 'boot/loader/entries'
        return real_path(*args)

    def readlink(target, **kwargs):
        if target in ('/proc/self/ns/mnt', '/proc/1/ns/mnt'):
            return 'mnt:[1]' if dut.shared_namespace or target.startswith('/proc/1/') else 'mnt:[2]'
        return real_readlink(target, **kwargs)

    def bypassed(*args, **kwargs):
        raise AssertionError('A program was started without the bounded runner')

    monkeypatch.setattr(agent, 'Path', path)
    monkeypatch.setattr(agent.device, 'Path', path)
    monkeypatch.setattr(agent.device, 'run_command', dut.run_command)
    monkeypatch.setattr(agent.device, 'MOUNT_PARENT', str(dut.run))
    monkeypatch.setattr(agent.device, 'MOUNTINFO', str(dut.mountinfo))
    monkeypatch.setattr(agent.os, 'geteuid', lambda: dut.euid)
    monkeypatch.setattr(agent.os, 'readlink', readlink)
    monkeypatch.setattr(agent.shutil, 'which', lambda tool: None if tool in dut.missing_tools else '/usr/bin/' + tool)
    monkeypatch.setattr(agent.device.subprocess, 'Popen', bypassed)
    monkeypatch.setattr(agent.device.subprocess, 'check_output', bypassed)
    return dut


def stage(dut, action):
    """Drive the real lifecycle up to ``action``; return the request the host would send for it."""
    request = {'token': TOKEN, 'kind': 'Minimal'}
    if action == 'preflight':
        return request
    request['original'] = dut.live('preflight', request)
    if action in ('create', 'runtime'):
        return request
    request['target_uuid'] = dut.live('create', request)['subvolume']['UUID']
    dut.boot(CLONE)
    if action == 'seed':
        return request
    point = dut.live('seed', request)
    request.update(snapshot=point['snapshot'], snapshot_subvolume=point['snapshot_subvolume'])
    if action == 'change':
        return request
    dut.live('change', request)
    dut.boot('@Desktop')
    if action == 'rollback':
        return request
    request['target_uuid'] = dut.live('rollback', request)['subvolume']['UUID']
    assert action == 'cleanup'
    return request


@pytest.mark.parametrize('stock_state', ['absent', 'present', 'writable'])
def test_install_router_uses_only_matching_readonly_stock(dut, monkeypatch, stock_state):
    stock = '@stock-snapshots/@Router_1299_stock'
    archive = Path(f'/var/tmp/fone-nightly-{TOKEN[:12]}/Router_1299_stock_inc_pack.zst')
    monkeypatch.setattr(dut.agent.device, 'ROOT', dut.volume / '@Desktop')
    if stock_state != 'absent':
        dut.copy(STOCK, stock, readonly=stock_state == 'present')
    original_entry = dut.entry('@Desktop').read_bytes()

    def receive(top, source, build, pack, uploaded):
        assert (top, source, build, uploaded) == (dut.top, dut.top / stock, '1299', archive)
        dut.copy(STOCK, stock, readonly=True)

    receive_stock = Mock(side_effect=receive)
    monkeypatch.setattr(dut.agent.device, 'receive_stock', receive_stock)
    request = {'archive': str(archive), 'pack': {'size': 48}}
    if stock_state == 'writable':
        with pytest.raises(RuntimeError, match='read-only bootable root'):
            dut.agent.device.install_router_profile(request)
        assert not dut.changes()
    else:
        assert dut.agent.device.install_router_profile(request) == {'created': True, 'build': '1299'}
        assert dut.subvolumes['@Router']['Parent UUID'] == dut.subvolumes[stock]['UUID']
        assert dut.entry('@Router').is_file()
    assert receive_stock.called == (stock_state == 'absent')
    assert dut.entry('@Desktop').read_bytes() == original_entry
    assert dut.booted == '@Desktop' and dut.settled()


def test_router_installer_rejects_archive_from_another_build(dut, monkeypatch):
    monkeypatch.setattr(dut.agent.device, 'ROOT', dut.volume / '@Desktop')
    with pytest.raises(ValueError, match='does not match the running rootfs'):
        dut.agent.device.install_router_profile({
            'archive': f'/var/tmp/fone-nightly-{TOKEN[:12]}/Router_1300_stock_inc_pack.zst',
        })
    assert not dut.calls


@pytest.mark.parametrize('state', ['installed', 'missing', 'upload-error', 'install-error'])
def test_ensure_router_downloads_booted_build_and_removes_upload(monkeypatch, tmp_path, state):
    archive = tmp_path / 'archive'
    archive.write_bytes(b'packed stock')
    pack = {'size': archive.stat().st_size, 'sha256': 'a' * 64, 'url': 'https://build.test/router'}
    lookup = Mock(return_value=pack)
    download = Mock(return_value=archive)
    monkeypatch.setattr(media_stock, 'profile_stock_pack', lookup)
    monkeypatch.setattr(candidates, 'download_archive', download)
    monkeypatch.setattr(Profiles, 'snapshot', lambda self: {
        'profiles': [{'name': '@Router'}] if state == 'installed' else [{'name': '@Desktop'}],
    })
    upload = Mock(side_effect=Failure('upload failed') if state == 'upload-error' else None)
    result = {'status': 'passed', 'value': {'created': True}}
    if state == 'install-error':
        result = {'status': 'failed', 'error': 'create-profile failed'}
    run = Mock(return_value=SimpleNamespace(returncode=int(state == 'install-error'),
                                            stdout=json.dumps(result).encode()))
    context = SimpleNamespace(expected={'BUILD_ID': '1299'}, remote=f'/var/tmp/fone-nightly-{TOKEN[:12]}',
                              reporting=None, shell=SimpleNamespace(upload=upload, run=run))
    profiles = Profiles(context)
    from contextlib import nullcontext
    from tests.device_fixtures import ensure_router_profile
    reporting = SimpleNamespace(step=lambda _: nullcontext())
    ensure = ensure_router_profile.__wrapped__(SimpleNamespace(linux=SimpleNamespace(profiles=profiles)), context.expected, reporting)
    if state == 'installed':
        ensure()
        lookup.assert_not_called()
        run.assert_not_called()
        return
    if state.endswith('-error'):
        with pytest.raises((Failure, AssertionError), match='upload failed|create-profile failed'):
            ensure()
    else:
        ensure()
    lookup.assert_called_once_with('Router', '1299')
    assert download.call_args.args[0] == {**pack, 'size_bytes': pack['size']}
    remote = context.remote + '/Router_1299_stock_inc_pack.zst'
    upload.assert_called_once_with(remote, b'packed stock', 'upload-router-stock')
    assert run.call_args.args[0] == ['rm', '-f', remote]
    if state != 'upload-error':
        installer = run.call_args_list[0]
        assert installer.args[0][-1] == 'install-router'
        assert json.loads(installer.kwargs['input']) == {'pack': pack, 'archive': remote}


MODES = {'preflight': 'ro', 'create': 'rw', 'seed': 'ro', 'change': 'ro', 'runtime': 'ro',
         'rollback': 'ro', 'cleanup': 'rw'}


def test_whole_lifecycle_returns_the_device_to_its_original_state_through_minimal_mounts(dut):
    before = tree(dut.volume)
    request = {'token': TOKEN, 'kind': 'Minimal'}

    original = dut.live('preflight', request)
    assert set(original) == {'name', 'filesystem_uuid', 'subvolume', 'guard', 'runtime', 'catalog', 'entries',
                             'source', 'stock_subvolume', 'stock_release', 'stock_kernels',
                             'stock_default_target', 'name_new'}
    assert (original['name'], original['name_new'], original['source']) == ('@Desktop', CLONE, STOCK)
    assert original['filesystem_uuid'] == FSUUID and set(original['guard']) == {'@Desktop', '@Minimal'}
    assert original['stock_kernels'] == ['7.3'] and original['stock_default_target'] == 'multi-user.target'
    assert set(original['runtime']) == {'fstype', 'fsroot', 'uuid', 'kernel', 'boot_id', 'ssh_invocation',
                                        'hostname', 'running_hostname', 'profile', 'ssh_active', 'default_target',
                                        'default_target_active', 'system_running', 'failed_units',
                                        'origin_sentinel'}
    assert original['runtime']['default_target_active'] == 'active'
    assert original['runtime']['system_running'] == 'running'
    assert tree(dut.volume) == before, 'A preflight only reads'
    request['original'] = original

    created = dut.live('create', request)
    assert set(created) == {'name', 'subvolume', 'release', 'hostname', 'state', 'machine_id'}
    assert created['name'] == CLONE and created['subvolume']['Parent UUID'] == original['stock_subvolume']['UUID']
    request['target_uuid'] = created['subvolume']['UUID']
    dut.boot(CLONE)

    point = dut.live('seed', request)
    assert set(point) == {'runtime', 'snapshot', 'snapshot_subvolume', 'snapshot_readonly'}
    assert point['snapshot'] == OWN_SNAPSHOT and point['snapshot_readonly'] is True
    assert point['runtime']['profile']['state'] == {'changed.conf': 'before-' + TOKEN + '\n',
                                                    'removed.conf': 'keep-' + TOKEN + '\n', 'added.conf': None}
    request.update(snapshot=point['snapshot'], snapshot_subvolume=point['snapshot_subvolume'])

    changed = dut.live('change', request)
    assert changed['profile']['state'] == {'changed.conf': 'after-' + TOKEN + '\n', 'removed.conf': None,
                                           'added.conf': 'added-' + TOKEN + '\n'}
    assert changed['hostname'] == changed['running_hostname'] == 'fone-minimal-' + TOKEN[:8]
    dut.boot('@Desktop')

    active = dut.live('runtime', request)
    assert active['fsroot'] == '/@Desktop' and active['origin_sentinel'] == 'original-' + TOKEN + '\n'
    assert active['boot_id'] != original['runtime']['boot_id']

    restored = dut.live('rollback', request)
    assert restored['subvolume']['Parent UUID'] == point['snapshot_subvolume']['UUID']
    assert restored['state'] == point['runtime']['profile']['state']
    request['target_uuid'] = restored['subvolume']['UUID']

    final = dut.live('cleanup', request)
    assert set(final) == {'runtime', 'guard', 'catalog', 'entries'}
    assert all(final[key] == original[key] for key in ('guard', 'catalog', 'entries'))
    assert final['runtime']['origin_sentinel'] is None
    assert tree(dut.volume) == before and dut.settled()
    assert dut.modes == [MODES[action] for action in
                         ('preflight', 'create', 'seed', 'change', 'runtime', 'rollback', 'cleanup')]

    # Every command is bounded: slow product tools by SLOW, the unmount by reserved time.
    agent = dut.agent
    for call in dut.calls:
        tool, help_only = call['argv'][0], call['argv'][1:] == ['--help']
        if tool == 'umount':
            assert (call['timeout'], call['reserved']) == (agent.device.RELEASE_BUDGET, True)
        else:
            assert call['reserved'] is False
            assert call['timeout'] == (agent.device.SLOW if tool in SLOW_TOOLS and not help_only else agent.device.QUICK), call
    assert dut.changes() == WRITERS


def test_catalog_probe_mounts_read_only_and_keeps_its_plain_reply(dut):
    code, line = dut.agent.main(['-c'], None)
    value = json.loads(line)
    assert code == 0 and set(value) == {'root', 'listing', 'entries'}
    assert value['root'] == {'source': '/dev/mmcblk0p3[/@Desktop]', 'fstype': 'btrfs',
                             'fsroot': '/@Desktop', 'uuid': FSUUID}
    assert [entry['name'] for entry in value['entries']] == ['Desktop.conf', 'Minimal.conf']
    assert all(file['present'] for entry in value['entries'] for file in entry['files'])
    assert dut.modes == ['ro'] and dut.settled() and not dut.changes()


def refuse(action, sabotage, error, message, *, mode, writers=()):
    return pytest.param(action, sabotage, error, message, mode, set(writers),
                        id=action + ': ' + sabotage.__name__.replace('_', ' '))


def uppercase_token(dut, request): request['token'] = 'A' * 32
def unknown_kind(dut, request): request['kind'] = 'Server'
def not_root(dut, request): dut.euid = 1000
def service_mount_namespace(dut, request): dut.shared_namespace = True
def root_is_not_btrfs(dut, request): dut.fstype = 'ext4'
def root_is_not_a_named_profile(dut, request): dut.booted = 'rootfs'
def another_filesystem(dut, request): dut.fsuuid = FSUUID.replace('1', '9')
def original_subvolume_replaced(dut, request): dut.subvolumes['@Desktop']['UUID'] = 'replaced'
def no_preflight_receipt(dut, request): del request['original']
def nothing(dut, request): pass
def tool_missing(dut, request): dut.missing_tools.add('delete-snapshot')
def installed_profile_missing(dut, request): shutil.rmtree(dut.volume / '@Minimal')
def stock_is_writable(dut, request): dut.subvolumes[STOCK]['ro'] = False
def stock_has_no_systemd(dut, request): (dut.volume / STOCK / 'usr/lib/systemd/systemd').unlink()
def clone_already_exists(dut, request): (dut.volume / CLONE).mkdir()
def booted_from_shipped_profile(dut, request): dut.boot('@Minimal')
def booted_from_original(dut, request): dut.boot('@Desktop')
def booted_from_clone(dut, request): dut.boot(CLONE)
def clone_was_replaced(dut, request): request['target_uuid'] = 'someone-else'
def restore_point_was_replaced(dut, request): request['snapshot_subvolume'] = {'UUID': 'someone-else'}
def user_snapshot(dut, request): request['snapshot'] = '@snapshots/@Desktop_20261110_manual'


def snapshot_tool_without_profile_option(dut, request):
    dut.faults['create-snapshot'] = lambda argv: (0, 'Usage: create-snapshot [-y] [<label>]\n', '')


def profile_of_unknown_origin(dut, request):
    (dut.volume / '@Minimal/etc/profile_origin').write_text('origin_stock_name=@Minimal_custom_stock\n')


def sentinel_already_exists(dut, request):
    (dut.volume / '@Desktop/etc' / ('fone-profile-origin-' + TOKEN)).write_text('stale\n')


def sentinel_was_changed(dut, request):
    (dut.volume / '@Desktop/etc' / ('fone-profile-origin-' + TOKEN)).write_text('original-' + OTHER_TOKEN + '\n')


def snapshot_of_another_scenario(dut, request):
    request['snapshot'] = '@snapshots/' + CLONE + '_20261110_fone-' + OTHER_TOKEN


def snapshot_of_another_clone(dut, request):
    request['snapshot'] = '@snapshots/@Minimal_FoTest_' + OTHER_TOKEN + '_20261110_fone-' + TOKEN


def snapshot_tool_creates_nothing(dut, request):
    dut.faults['create-snapshot'] = lambda argv: (0, '', '')


def snapshot_tool_creates_two(dut, request):
    def twice(argv):
        dut.copy(CLONE, OWN_SNAPSHOT, readonly=True)
        dut.copy(CLONE, OWN_SNAPSHOT.replace('20261110', '20261111'), readonly=True)
        return 0, '', ''
    dut.faults['create-snapshot'] = twice


def snapshot_tool_ignores_the_label(dut, request):
    def unlabelled(argv):
        dut.copy(CLONE, '@snapshots/' + CLONE + '_20261110', readonly=True)
        return 0, '', ''
    dut.faults['create-snapshot'] = unlabelled


IDENTITY = 'Invalid profile scenario identity'
OUTSIDE = 'Refusing data changes outside the booted owned profile'
CREATION = 'Creation must start from the original root with absent test paths'


@pytest.mark.parametrize('action,sabotage,error,message,mode,writers', [
    # Shared guards, before anything is mounted.
    refuse('create', uppercase_token, ValueError, IDENTITY, mode=None),
    refuse('cleanup', unknown_kind, ValueError, IDENTITY, mode=None),
    refuse('create', not_root, RuntimeError, 'requires root in a private mount namespace', mode=None),
    refuse('cleanup', service_mount_namespace, RuntimeError, 'requires root in a private mount namespace', mode=None),
    refuse('preflight', root_is_not_btrfs, RuntimeError, 'Expected a named product profile on Btrfs', mode=None),
    refuse('preflight', root_is_not_a_named_profile, RuntimeError, 'Expected a named product profile', mode=None),
    refuse('cleanup', another_filesystem, RuntimeError, 'DUT filesystem identity changed', mode=None),
    # Shared guards on the mounted volume.
    refuse('runtime', original_subvolume_replaced, RuntimeError, 'Original profile subvolume identity changed', mode='ro'),
    refuse('create', original_subvolume_replaced, RuntimeError, 'Original profile subvolume identity changed', mode='rw'),
    refuse('rollback', no_preflight_receipt, ValueError, 'Missing original profile receipt', mode='ro'),
    refuse('destroy', nothing, ValueError, 'Unknown real profile action: destroy', mode='ro'),
    # preflight
    refuse('preflight', tool_missing, RuntimeError, 'Missing product tool: delete-snapshot', mode='ro'),
    refuse('preflight', snapshot_tool_without_profile_option, RuntimeError, 'cannot target a profile', mode='ro'),
    refuse('preflight', installed_profile_missing, RuntimeError, 'Shipped profile is not installed: @Minimal', mode='ro'),
    refuse('preflight', profile_of_unknown_origin, RuntimeError, 'does not identify a shipped golden base', mode='ro'),
    refuse('preflight', stock_is_writable, RuntimeError, 'Shipped golden base is not read-only', mode='ro'),
    refuse('preflight', stock_has_no_systemd, RuntimeError, 'not a bootable systemd product root', mode='ro'),
    refuse('preflight', clone_already_exists, RuntimeError, 'Test-owned paths already exist', mode='ro'),
    refuse('preflight', sentinel_already_exists, RuntimeError, 'Test-owned paths already exist', mode='ro'),
    # create
    refuse('create', booted_from_shipped_profile, RuntimeError, CREATION, mode='rw'),
    refuse('create', clone_already_exists, RuntimeError, CREATION, mode='rw'),
    refuse('create', sentinel_already_exists, RuntimeError, CREATION, mode='rw'),
    # seed and change write into the running root, so it must be the owned clone.
    refuse('seed', booted_from_original, RuntimeError, OUTSIDE, mode='ro'),
    refuse('seed', clone_was_replaced, RuntimeError, OUTSIDE, mode='ro'),
    refuse('seed', snapshot_tool_creates_nothing, RuntimeError, 'did not create one restore point',
           mode='ro', writers=['create-snapshot']),
    refuse('seed', snapshot_tool_creates_two, RuntimeError, 'did not create one restore point',
           mode='ro', writers=['create-snapshot']),
    refuse('seed', snapshot_tool_ignores_the_label, RuntimeError, 'Unexpected restore-point identity',
           mode='ro', writers=['create-snapshot']),
    refuse('change', booted_from_original, RuntimeError, OUTSIDE, mode='ro'),
    refuse('change', clone_was_replaced, RuntimeError, OUTSIDE, mode='ro'),
    # rollback
    refuse('rollback', booted_from_clone, RuntimeError, 'Rollback must run from the original root', mode='ro'),
    refuse('rollback', user_snapshot, RuntimeError, 'Refusing a restore point outside this scenario', mode='ro'),
    refuse('rollback', snapshot_of_another_scenario, RuntimeError, 'Refusing a restore point outside', mode='ro'),
    refuse('rollback', snapshot_of_another_clone, RuntimeError, 'Refusing a restore point outside', mode='ro'),
    refuse('rollback', restore_point_was_replaced, RuntimeError, 'Restore-point identity changed', mode='ro'),
    refuse('rollback', clone_was_replaced, RuntimeError, 'rolled back was replaced unexpectedly', mode='ro'),
    # cleanup
    refuse('cleanup', booted_from_clone, RuntimeError, 'Cleanup requires the exact original mounted profile', mode='rw'),
    refuse('cleanup', original_subvolume_replaced, RuntimeError, 'Original profile subvolume identity changed', mode='rw'),
    refuse('cleanup', sentinel_was_changed, RuntimeError, 'Original profile sentinel was changed',
           mode='rw', writers=['delete-profile', 'delete-snapshot']),
])
def test_guard_refuses_before_the_product_is_changed(dut, action, sabotage, error, message, mode, writers):
    request = stage(dut, action if action in MODES else 'create')
    sabotage(dut, request)
    began, mounts, before = len(dut.calls), len(dut.modes), tree(dut.volume)
    with pytest.raises(error, match=message) as refusal:
        dut.agent.live(action, request)
    assert dut.modes[mounts:] == ([mode] if mode else [])
    assert dut.changes(began) == writers
    assert dut.settled() and not hasattr(refusal.value, 'release_failure')
    if not writers:
        assert tree(dut.volume) == before
    if sabotage is sentinel_was_changed:
        sentinel = dut.volume / '@Desktop/etc' / ('fone-profile-origin-' + TOKEN)
        assert sentinel.read_text() == 'original-' + OTHER_TOKEN + '\n', 'A foreign sentinel is not ours to remove'


def test_cleanup_deletes_only_objects_that_carry_this_scenario_token(dut):
    request = stage(dut, 'rollback')
    other_clone = '@Minimal_FoTest_' + OTHER_TOKEN
    foreign = ['@Desktop_old_20261110',                                        # a user's kept profile
               other_clone,                                                    # another scenario's clone
               other_clone + '_old_20261110',
               '@snapshots/' + other_clone + '_20261110_fone-' + OTHER_TOKEN,  # and its restore point
               '@snapshots/' + other_clone + '_20261110_fone-' + TOKEN,        # our label on another profile
               '@snapshots/' + CLONE + '_20261110_fone-' + OTHER_TOKEN,        # another label on our name
               '@snapshots/' + CLONE + '_20261110_manual',
               '@snapshots/@Desktop_20261110_fone-' + TOKEN,
               '@snapshots/x' + CLONE + '_20261110_fone-' + TOKEN]
    owned = [CLONE + '_old_20261110', CLONE + '_old_20261110_1']                # left by a replaced clone
    for path in foreign + owned:
        dut.copy('@Minimal', path)
    began = len(dut.calls)

    final = dut.live('cleanup', request)

    deleted = [call['argv'] for call in dut.calls[began:] if call['argv'][0] in WRITERS]
    assert sorted(deleted) == sorted([['delete-profile', '-y', CLONE], ['delete-snapshot', '-y', OWN_SNAPSHOT]]
                                     + [['delete-profile', '-y', path] for path in owned])
    assert all((dut.volume / path / 'etc/os-release').is_file() for path in foreign)
    assert set(final['catalog']) == set(request['original']['catalog']) | set(foreign)
    assert not (dut.volume / '@Desktop/etc' / ('fone-profile-origin-' + TOKEN)).exists() and dut.settled()


@pytest.mark.parametrize('action,sabotage,own_error', [
    ('create', booted_from_shipped_profile, CREATION),  # a refused action
    ('create', nothing, None),                          # a completed one, mounted read-write
    ('cleanup', sentinel_was_changed, 'Original profile sentinel was changed'),
    ('runtime', nothing, None),
])
@pytest.mark.parametrize('umount,detail', [('busy', 'umount exited 32: umount: {}: target is busy.'),
                                           ('lying', '')])
def test_failed_unmount_leaves_the_mounted_filesystem_untouched_and_keeps_the_action_error(
        dut, action, sabotage, own_error, umount, detail):
    request = stage(dut, action)
    sabotage(dut, request)
    dut.umount = umount
    began = len(dut.calls)
    with pytest.raises(RuntimeError) as failure:
        dut.agent.live(action, request)

    mountpoint = dut.top
    assert mountpoint is not None and mountpoint.parent == dut.run
    assert dut.at_umount and tree(mountpoint) == dut.at_umount, 'Nothing under a mountpoint may be deleted'
    assert (mountpoint / '@Desktop/etc/os-release').is_file() and dut.tools(began).count('umount') == 1
    left = 'top-level volume was left mounted at ' + str(mountpoint)
    left += ': ' + detail.format(mountpoint) if detail else ''
    reply = dut.agent.failure_reply(failure.value)
    if own_error:
        assert str(failure.value) == own_error and failure.value.release_failure == left
        assert reply == {'status': 'failed', 'error': 'RuntimeError: ' + own_error + '; cleanup: ' + left}
    else:
        assert reply == {'status': 'failed', 'error': 'RuntimeError: ' + left}


def test_unmount_is_verified_from_kernel_state_not_from_the_exit_status(dut):
    request = stage(dut, 'runtime')
    dut.umount = 'lazy'  # exits 32, yet the kernel no longer lists the mount
    assert dut.live('runtime', request)['fsroot'] == '/@Desktop'
    assert dut.settled()


@pytest.mark.parametrize('mount,message,unmounts', [('refused', 'mount exited 32: .*wrong fs type', 0),
                                                    ('late', 'mount timed out', 1)])
def test_failed_mount_removes_only_an_unmounted_empty_directory(dut, mount, message, unmounts):
    request = stage(dut, 'create')
    before = tree(dut.volume)
    dut.mount = mount
    began = len(dut.calls)
    with pytest.raises(RuntimeError, match=message):
        dut.agent.live('create', request)
    # A mount that completed while its command timed out is unmounted, never swept.
    assert dut.tools(began).count('umount') == unmounts and not dut.changes(began)
    assert dut.settled() and tree(dut.volume) == before


def test_reply_envelope_of_the_command_line_is_unchanged(dut):
    request = stage(dut, 'runtime')
    main = dut.agent.main

    code, line = main(['-c', 'live', 'runtime'], io.StringIO(json.dumps(request)))
    assert code == 0 and set(json.loads(line)) == {'status', 'value'}
    assert json.loads(line)['status'] == 'passed' and json.loads(line)['value']['fsroot'] == '/@Desktop'

    dut.boot('@Minimal')
    assert main(['-c', 'live', 'create'], io.StringIO(json.dumps(request))) == (
        1, json.dumps({'status': 'failed', 'error': 'RuntimeError: ' + CREATION}))
    for argv in (['-c', 'live'], ['-c', 'snapshot', 'now'], ['-c', 'live', 'runtime', 'extra']):
        assert main(argv, io.StringIO('{}')) == (
            1, json.dumps({'status': 'failed', 'error': 'ValueError: Unexpected profile probe arguments'}))


# The bounded runner itself, with real short-lived processes.

@pytest.mark.parametrize('ignores_sigterm', [False, True])
def test_tool_past_its_time_is_killed_with_its_descendants_and_reports_its_last_output(monkeypatch, ignores_sigterm):
    agent = load_agent()
    monkeypatch.setattr(agent.device, 'TERM_GRACE', 0.3)
    script = ('trap "" TERM; ' if ignores_sigterm else '') + (
        'yes "progress line" | head -n 5000; sleep 60 & echo "child=$!"; '
        'echo "Another flipper-btrfs operation is in progress; waiting" >&2; sleep 60')
    began = time.monotonic()
    with pytest.raises(RuntimeError) as failure:
        agent.device.run_command(['sh', '-c', script], timeout=1)
    message = str(failure.value)

    assert time.monotonic() - began < 15
    assert message.startswith('sh timed out after 1.0 s: ')
    assert message.endswith('Another flipper-btrfs operation is in progress; waiting')
    assert len(message) <= agent.device.ERROR_TAIL + 40, 'The host puts this text into the test failure'
    child = int(re.search(r'child=(\d+)', message)[1])
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail('A descendant of the timed-out tool is still running')


def test_failed_tool_error_ends_with_its_own_diagnostics_and_warnings_do_not_pollute_parsed_output():
    agent = load_agent()
    with pytest.raises(RuntimeError) as failure:
        agent.device.run_command(['sh', '-c', 'yes filler | head -n 5000; echo "Error: Mount failed: busy" >&2; exit 3'])
    assert str(failure.value).startswith('sh exited 3: ') and str(failure.value).endswith('Error: Mount failed: busy')
    assert len(str(failure.value)) <= agent.device.ERROR_TAIL + 20

    assert agent.device.output(['sh', '-c', 'echo \'{"ok": true}\'; echo "WARNING: quota rescan" >&2']) == '{"ok": true}'
    result = agent.device.run_command(['sh', '-c', 'echo degraded; exit 1'], check=False)
    assert (result['returncode'], result['stdout'].strip()) == (1, 'degraded')


def test_commands_share_one_budget_that_leaves_reserved_time_for_the_unmount():
    agent = load_agent()
    agent.device.start_budget(0.5)
    began = time.monotonic()
    with pytest.raises(RuntimeError, match=r'sleep timed out after 0\.[0-9] s'):
        agent.device.run_command(['sleep', '30'], timeout=agent.device.SLOW)
    assert time.monotonic() - began < 10
    with pytest.raises(RuntimeError, match='true was not started: the probe has used up its time budget'):
        agent.device.run_command(['true'])
    assert agent.device.run_command(['true'], timeout=agent.device.RELEASE_BUDGET, reserved=True)['returncode'] == 0


def test_worst_case_run_ends_before_the_host_stops_waiting(tmp_path):
    agent = load_agent()
    stop = agent.device.TERM_GRACE + agent.device.KILL_GRACE
    release = agent.device.RELEASE_BUDGET + stop
    scenario = ProfileScenario(SimpleNamespace(reporting=None, known_hosts=tmp_path / 'hosts'), 'Desktop', lab=Mock())
    scenario.helper.run = Mock(return_value={'exit_code': 0, 'status': 'passed', 'value': {}})
    scenario._probe('runtime')
    execution = scenario.helper.run.call_args.kwargs
    assert agent.device.LIVE_BUDGET + stop + release < execution['seconds']
    assert execution['seconds'] + execution['kill_after'] < execution['timeout']
    snapshot_timeout = int(re.search(r'timeout=(\d+)', inspect.getsource(Profiles.snapshot))[1])
    assert agent.device.CATALOG_BUDGET + stop + release < snapshot_timeout
    assert agent.device.QUICK < agent.device.SLOW < agent.device.LIVE_BUDGET
