"""Exercise the updater command lines produced by both profile agents."""
from contextlib import nullcontext
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.request import urlopen

import pytest

from fone_testing.infrastructure.builds import profile_stock
from fone_testing.platforms.linux.remote.profiles import update_index
from tests.e2e.user_update import agent, test_user_update
from tests.fixtures import user_update
from tests.linux.profiles import agent as loop


SOURCE = 'https://example.invalid/rootfs/pinned/'


@pytest.fixture
def update_selection(monkeypatch):
    monkeypatch.setattr(profile_stock, 'published_rootfs', Mock(return_value=(SOURCE, {})))
    return '1588', '1589'


def read_index(argv):
    assert argv[0] == 'env'
    env = dict(item.split('=', 1) for item in argv[1:] if '=' in item)
    with urlopen(env['FLIPPER_UPDATE_INDEX'], timeout=3) as stream:
        index = json.load(stream)
    channel, = index['channels']
    version, = channel['versions']
    files = {item['type']: item for item in version['files']}
    return files['profile-pack']['details']['profile_build'], files['bundle-manifest']['url']


def test_index_is_temporary_and_only_for_explicit_builds():
    with update_index('1588', None) as prefix:
        assert not prefix
    with update_index('1588', SOURCE + 'manifest.json') as prefix:
        index = prefix[1].split('=', 1)[1]
    with pytest.raises(OSError):
        urlopen(index, timeout=3)


class BootstrapCaptured(Exception):
    """Stop before any stock or mount operations after the updater invocation."""


def check_bootstrap(argv, options):
    assert read_index(argv) == (1588, SOURCE + 'manifest.json')
    assert list(argv[2:-1]) == ['update-profile', *options, '--force', '1588']
    raise BootstrapCaptured('bootstrap captured')


def test_loop_bootstrap_pins_the_requested_source(linux_update_request, tmp_path, monkeypatch, capsys):
    def run(*argv, **kwargs):
        if argv[0] != 'create-profile':
            check_bootstrap(argv, ['-d', '/dev/loop0'])

    volume = (tmp_path, '/dev/loop0', '@Desktop-Computer_1589_stock', tmp_path)
    monkeypatch.setattr(loop, 'volume', lambda **kwargs: nullcontext(volume))
    monkeypatch.setattr(loop.shutil, 'which', lambda tool: tool)
    monkeypatch.setattr(loop, 'run', run)
    monkeypatch.setattr(loop.sys, 'stdin', io.StringIO(json.dumps(linux_update_request)))
    loop.main()
    assert json.loads(capsys.readouterr().out)['error'] == 'bootstrap captured'


@pytest.fixture
def suite():
    return SimpleNamespace(resources=None, args=SimpleNamespace())


@pytest.fixture
def lab():
    return Mock()


@pytest.mark.parametrize('missing', [False, True])
def test_live_bootstrap_resolves_only_missing_stock(missing, user_update_session, monkeypatch, tmp_path):
    original = {'bootstrap_needed': missing, 'source': 'stock', 'bootstrap_source': 'base'}
    case = SimpleNamespace(original=original, request={'source_build': '1588'}, root={}, top=tmp_path, name='@test')
    monkeypatch.setattr(user_update, 'user_update_scenario', lambda *args, **kwargs: nullcontext(case))
    with user_update_session('1588', '1589') as scenario:
        if not missing:
            profile_stock.published_rootfs.assert_not_called()
            return
        profile_stock.published_rootfs.assert_called_once_with('1588')
        monkeypatch.setattr(agent.profile, 'Scenario', Mock())
        monkeypatch.setattr(agent.profile, 'create', Mock())
        monkeypatch.setattr(agent, 'write_state', Mock())
        monkeypatch.setattr(agent, 'protect_stocks', Mock())
        monkeypatch.setattr(agent.device, 'output', lambda argv, **kw: check_bootstrap(argv, ['--progress']))
        with pytest.raises(BootstrapCaptured):
            agent.create(scenario)


@pytest.mark.parametrize('fetch_package', [True, False])
def test_rejection_mirror_tracks_only_the_corrupt_package(tmp_path, monkeypatch, fetch_package):
    # A single raw Zstandard block containing b'abc'.
    original = bytes.fromhex('28 b5 2f fd 20 03 19 00 00 61 62 63')
    pack = {'path': 'Basic_1642_stock_pack.zst', 'size': len(original),
            'sha256': hashlib.sha256(original).hexdigest()}
    manifest = {'build': {'number': 1642, 'timestamp': 1}, 'files': [pack]}
    case = SimpleNamespace(origin=tmp_path, token='case', name='@test')
    (tmp_path / 'etc').mkdir()
    monkeypatch.setattr(agent, 'SCRATCH', str(tmp_path))
    monkeypatch.setattr(agent, 'invalid_candidate', lambda s: ('https://example.invalid/', manifest, pack))
    monkeypatch.setattr(agent.profile, 'require_booted_clone', lambda s: None)
    monkeypatch.setattr(agent, 'observation', lambda s: {})
    monkeypatch.setattr(agent.device, 'output', lambda argv, timeout: Path(argv[-2]).write_bytes(original))

    def updater(argv, **kwargs):
        build, url = read_index(argv)
        assert build == 1642
        assert url.startswith('http://127.0.0.1:')
        assert argv[-4:] == ['update-profile', '--progress', '1642', case.name]
        with urlopen(url, timeout=3) as stream:
            mirrored = json.load(stream)
            assert mirrored['files'] == [{**pack, 'size': len(original) + 8}]
        if fetch_package:
            with urlopen(url.removesuffix('manifest.json') + pack['path'], timeout=3) as stream:
                assert stream.read() == original + bytes.fromhex('50 2a 4d 18 00 00 00 00')
        return {'returncode': 1}

    monkeypatch.setattr(agent.device, 'run_command', updater)
    result = agent.reject(case)
    assert result['manifest'] == manifest
    assert result['package_served'] is fetch_package
    assert result['corrupt_sha256'] != pack['sha256']


def test_only_updater_checksum_failure_for_the_served_package_counts():
    name = 'Basic_1642_stock_pack.zst'
    command = {'returncode': 1, 'stdout': '', 'stderr': f'Error: Checksum mismatch on {name}; deleted'}
    result = {'package': {'path': name, 'sha256': 'original'}, 'corrupt_sha256': 'changed',
              'command': command, 'package_served': True}
    test_user_update.verify_package_rejection(result)
    with pytest.raises(AssertionError):
        test_user_update.verify_package_rejection({**result, 'package_served': False})
    for message in ("Restored data doesn't match checksum\nError: Receive failed: " + name,
                    'Error: Checksum mismatch on other.zst; deleted'):
        command['stderr'] = message
        with pytest.raises(AssertionError):
            test_user_update.verify_package_rejection(result)
