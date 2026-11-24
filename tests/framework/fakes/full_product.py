"""Synthetic resource observations for the complete nightly product catalog."""
from contextlib import contextmanager
from types import SimpleNamespace

from fone_testing.domains.applications.mediabox import HdmiAnalyzer, MediaBoxSmoke
from fone_testing.domains.profiles.operations import Profiles
from fone_testing.runtime.errors import Failure


class Profile:
    def __init__(self, ctx, kind, mode, *, update=None):
        self.ctx, self.kind, self.mode, self.update_builds = ctx, kind, mode, update
        self.request = {'token': 'a' * 32}
        self.changed = False
        self.clock = 0
        self.original = {
            'name': '@Desktop', 'name_new': '@' + kind + '_FoTest', 'filesystem_uuid': 'filesystem',
            'subvolume': {'UUID': 'origin'}, 'stock_subvolume': {'UUID': 'stock'},
            'stock_release': {'BUILD_ID': update[0] if update else '101'}, 'stock_kernels': ['fake'],
            'stock_default_target': 'multi-user.target', 'guard': {}, 'catalog': {}, 'entries': [],
            'update_guard': {}, 'media_build': '101',
        }
        self.original['runtime'] = self.runtime('@Desktop', self.original['subvolume'], '101')
        self.restored = {'runtime': self.original['runtime'], 'guard': {}, 'catalog': {}, 'entries': [],
                         'home_fixture_removed': True, 'desktop_restored': True, 'update_guard': {}}

    def runtime(self, name=None, subvolume=None, build=None):
        self.clock += 1
        value = getattr(self, 'target', None)
        if name is None:
            name, subvolume, build = value['name'], value['subvolume'], value['build']
        build = build or (value['build'] if name != self.original['name'] else '101')
        hostname = 'flipper-' + self.request['token'][:8] if self.changed and name != '@Desktop' else 'flipper'
        before = 'before-' + self.request['token'] + '\n'
        state = {'changed.conf': before, 'removed.conf': 'keep-' + self.request['token'] + '\n', 'added.conf': None}
        if self.changed:
            state = {'changed.conf': 'after-' + self.request['token'] + '\n', 'removed.conf': None,
                     'added.conf': 'added-' + self.request['token'] + '\n'}
        return {'fstype': 'btrfs', 'uuid': 'filesystem', 'fsroot': '/' + name, 'kernel': 'fake',
                'boot_id': 'synthetic-boot-' + str(self.clock),
                'profile': {'subvolume': subvolume, 'release': {'BUILD_ID': build}, 'hostname': hostname,
                            'machine_id': 'a' * 32, 'state': state},
                'hostname': hostname, 'running_hostname': hostname, 'ssh_active': 'active',
                'ssh_invocation': 'b' * 32, 'default_target_active': 'active',
                'default_target': 'multi-user.target', 'failed_units': '', 'system_running': 'running',
                'origin_sentinel': None}

    def create(self, **kwargs):
        self.target = {'name': self.original['name_new'], 'subvolume': {'UUID': 'clone', 'Parent UUID': 'stock'},
                       'release': self.original['stock_release'], 'machine_id': 'uninitialized',
                       'build': self.original['stock_release']['BUILD_ID']}
        return self.target

    def boot(self, name, subvolume, **kwargs):
        self.last = self.runtime(name, subvolume)
        if self.mode == 'profile-boot-failed' and self.kind == 'Minimal':
            self.last['profile']['release']['BUILD_ID'] = 'wrong'
        return self.last

    def snapshot(self):
        if self.update_builds:
            return {'observation': self.observe()}
        return {'snapshot_readonly': True, 'snapshot_subvolume': {'UUID': 'point'},
                'runtime': self.last}

    def change(self):
        self.changed = True

    def rollback(self):
        self.changed = False
        self.target = {**self.target, 'subvolume': {'UUID': 'rolled-back', 'Parent UUID': 'point'}}
        return self.target

    def observe(self, **kwargs):
        return {'runtime': self.last, 'home_sha256': 'c' * 64, 'config': {'theme': 'dark'},
                'desktop_single_click': 'true', 'connections': {'saved': 'd' * 64},
                'saved_connection_uuid': 'saved-connection', 'active_wifi': {'ssid': 'synthetic'}}

    def update(self):
        self.ctx.event('user-update-real-updater')
        target = self.update_builds[1]
        self.target = {**self.target, 'build': target,
                       'subvolume': {'UUID': 'updated', 'Parent UUID': 'target-stock'}}
        stock = '@stock-snapshots/@Desktop_' + target + '_stock'
        return {'command': {'returncode': 0}, 'target': self.target,
                'stock': {'build': target, 'kernels': ['fake'], 'default_target': 'multi-user.target'},
                'observation': {'catalog': {stock: {'uuid': 'target-stock'}}}}

    def reject_invalid_package(self):
        self.ctx.event('user-update-corrupt-package')
        unchanged = {'catalog': {}, 'entries': [], 'runtime': self.last}
        return {'corrupt_sha256': 'b' * 64, 'package': {'sha256': 'a' * 64},
                'command': {'returncode': 1, 'stdout': '', 'stderr': 'checksum mismatch'},
                'before': unchanged, 'after': unchanged}


def install(suite_class, mode):
    @contextmanager
    def scenario(self, kind, *, media_smoke=False):
        self.context.event('functional-boot-' + kind)
        yield Profile(self.context, kind, mode)

    @contextmanager
    def user_update(self, source, target):
        self.context.event('user-update-create')
        profile = Profile(self.context, 'Desktop', mode, update=(source, target))
        if mode == 'user-update-failed':
            profile.observe = lambda **kwargs: {'runtime': profile.last, 'home_sha256': None}
        yield profile

    def snapshot(self):
        names = ('Desktop', 'Minimal', 'Router', 'TV-Media-Box')
        return {'root': {'fstype': 'btrfs', 'fsroot': '/@Desktop'},
                'profiles': [{'name': '@' + n, 'booted': n == 'Desktop'} for n in names],
                'entries': [{'fields': {'version': '101', 'options': ['rootflags=subvol=@' + n]},
                             'files': [{'kind': k, 'present': True} for k in ('linux', 'initrd')]} for n in names]}

    Profiles.scenario, Profiles.user_update, Profiles.snapshot = scenario, user_update, snapshot
    from fone_testing.domains.profiles import update_source
    update_source.release_source = lambda target: {'source': '100', 'target': target, 'synthetic': True}
    from fone_testing.infrastructure.transports import usb
    usb.devices = lambda vendor, product=None: [{'vendor': '37c1', 'product': 'f12f',
        'serial': 'synthetic-dut', 'status': 'OK', 'name': 'Synthetic DUT'}]

    original_init = suite_class.__init__
    def initialize(self, args):
        original_init(self, args)
        self.shell.upload = lambda *a, **kw: self.event('synthetic-profile-upload')
        self.shell.run = lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b'')
    suite_class.__init__ = initialize

    from fone_testing.domains.applications import mediabox
    mediabox.read_lease = lambda: {'duts': [{'name': 'dut0', 'place': 'fone01', 'kind': 'probe',
        'state': 'linux', 'network': {'address': '192.0.2.1', 'username': 'synthetic'}, 'usb': {'dut': {}},
        'uarts': {**dict.fromkeys(('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'), {}),
                  'hdmi-rx': {'path': '/dev/fo/fone01/hdmi-rx', 'baud': 57600}}}]}
    import sys
    class Port:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def reset_input_buffer(self): pass
    sys.modules['serial'] = SimpleNamespace(Serial=Port)
    HdmiAnalyzer.select_1080p = lambda self: None
    HdmiAnalyzer.wait_for_picture = lambda self: {'timing': '<1920x1080.p.60Hz.CS0>', 'crc': 42}
    def sample(self, values, seconds=8):
        if mode == 'hdmi-failed': raise Failure('Synthetic missing HDMI signal')
        values.extend([42, 42, 42] if self.phase == 'pause' else [1, 2, 3])
    HdmiAnalyzer.sample = sample
    # Keep the real exercise(), motion, pause and restoration assertions running.
    original_analyzer_init = HdmiAnalyzer.__init__
    analyzers = []
    def analyzer_init(self, port):
        original_analyzer_init(self, port)
        analyzers.append(self)
    HdmiAnalyzer.__init__ = analyzer_init
    def kodi(self, action):
        self.context.event('hdmi-' + action)
        if action != 'state':
            self.synthetic_playback = action
        current = self.synthetic_playback
        analyzers[-1].phase = current
        return {'speed': 0 if current == 'pause' else 1,
                'position': {'play': 1, 'pause': 3, 'resume': 5}.get(current, 0)}
    MediaBoxSmoke.kodi = kodi
