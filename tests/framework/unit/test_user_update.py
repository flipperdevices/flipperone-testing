"""Regressions in package corruption, profile identity and update finalization."""
from contextlib import nullcontext
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sys

from fone_testing.domains.profiles.user_update import UserUpdateScenario
from fone_testing.platforms.linux.scenarios import SCENARIO_GUARD, Scenarios
from fone_testing.runtime.errors import CommandTimeout, ConnectionLost, Failure, NotLaunched
from fone_testing.runtime.paths import AGENTS_ROOT
from tests.framework.fakes.scenario_loader import fresh, load
from tests.framework.fakes.scenario_shell import ScenarioShell, split_guarded

profiles = load('profiles')
_profile_volume = load('_profile_volume')

BOOT = '00000000-0000-0000-0000-000000000001'
SCENARIOS_DIR = '/var/tmp/test/scenarios'
# user_update_control.py (source-sent) keeps its {status, value} reply; the scenario replies with the envelope.
STOPPED = b'{"status":"passed","value":{"stopped":true}}'
PASSED = b'{"status":"passed","value":{"seen":true},"error":null,"diagnostics":{},"steps":[]}\n'
BOOM = b'{"status":"failed","value":null,"error":"boom","diagnostics":{},"steps":[]}\n'
# What user-update delivers: its scenario file and its two declared siblings.
DELIVERED = ('user_update.py', 'profiles.py', '_profile_volume.py')


def runner_context(tmp_path, shell, **fields):
    """A user-update context whose probes reach the scenario runner over ``shell``."""
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
                              network={'username': 'user'}, remote='/var/tmp/test', reporting=None, secrets=[],
                              remaining=lambda n: n, shell=shell, **fields)
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    return context


@pytest.fixture
def agent(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'profiles', profiles)
    monkeypatch.setitem(sys.modules, '_profile_volume', _profile_volume)
    module = fresh('user_update')
    module.SCRATCH = str(tmp_path)
    return module


@pytest.fixture
def scenario(agent, tmp_path):
    request = {'token': 'b' * 32, 'kind': 'Desktop', 'username': 'user',
               'source_build': '1190', 'target_build': '1200',
               'original': {'name': '@Original', 'catalog': {}}}
    value = agent.profile.Scenario(request, {'fsroot': '/@Original'}, tmp_path)
    (value.origin / 'etc').mkdir(parents=True)
    return value


def test_invalid_package_uses_real_digest_and_keeps_manifest_unchanged(agent, monkeypatch, tmp_path, scenario):
    payload = b'real test stream ending in a checksum'
    pack = {'path': 'Minimal_1200_stock_pack.zst', 'size': len(payload),
            'sha256': hashlib.sha256(payload).hexdigest()}
    manifest = {'build': {'number': 1200, 'timestamp': '2026-11-17T00:00:00Z'}, 'files': [pack]}
    before, after = {'catalog': {'root': 'uuid'}}, {'catalog': {'root': 'uuid'}}
    observed = iter([before, after])
    monkeypatch.setattr(agent.profile, 'require_booted_clone', lambda _: None)
    monkeypatch.setattr(agent, 'invalid_candidate', lambda _: ('https://example.invalid/build/', manifest, pack))
    monkeypatch.setattr(agent, 'observation', lambda _: next(observed))
    def download(argv, **kwargs):
        Path(argv[argv.index('-o') + 1]).write_bytes(payload)
        return ''
    monkeypatch.setattr(agent.profile, 'output', download)
    calls = []
    def updater(argv, **kwargs):
        calls.append(argv)
        import urllib.request
        base = argv[1].split('=', 1)[1]
        with urllib.request.urlopen(base + 'build/manifest.json') as response:
            assert json.load(response) == manifest
        with urllib.request.urlopen(base + 'build/' + pack['path']) as response:
            received = response.read()
        assert received[:-1] == payload[:-1]
        assert received[-1] == payload[-1] ^ 1
        assert len(received) == len(payload)
        return {'returncode': 1, 'stdout': 'Removed incomplete stock', 'stderr': 'checksum failed'}
    monkeypatch.setattr(agent.profile, 'run_command', updater)
    result = agent.reject(scenario)
    assert result['before'] == before and result['after'] == after
    assert result['package'] == pack and result['manifest'] == manifest
    assert result['corrupt_sha256'] != pack['sha256']
    assert calls[0][-4:] == ['update-profile', '--progress', '1200', scenario.name]
    assert '--force' not in calls[0]


def test_bad_original_download_never_reaches_the_product_updater(agent, monkeypatch, scenario):
    pack = {'path': 'Minimal_1200_stock_pack.zst', 'size': 4, 'sha256': '0' * 64}
    monkeypatch.setattr(agent.profile, 'require_booted_clone', lambda _: None)
    monkeypatch.setattr(agent, 'invalid_candidate', lambda _: ('https://example.invalid/', {'build': {'number': 1200}}, pack))
    monkeypatch.setattr(agent.profile, 'output', lambda argv, **_: Path(argv[argv.index('-o') + 1]).write_bytes(b'bad!'))
    command = Mock(side_effect=AssertionError('Updater must not run'))
    monkeypatch.setattr(agent.profile, 'run_command', command)
    with pytest.raises(RuntimeError, match='Original published package'):
        agent.reject(scenario)
    command.assert_not_called()


def test_rejection_selects_a_missing_real_build_on_the_target_channel(agent, monkeypatch, tmp_path):
    stocks = tmp_path / '@stock-snapshots'
    stocks.mkdir()
    (stocks / '@Minimal_1200_stock').mkdir()
    (stocks / '@Desktop_1200_stock').mkdir()
    def manifest(number, branch):
        return {'build': {'number': number}, 'sourcestamps': [{'codebase': 'buildscripts', 'branch': branch}],
                'files': [{'path': f'{kind}_{number}_stock{suffix}_pack.zst'}
                          for kind, suffix in [('Minimal', ''), ('Desktop', '_inc')]]}
    rows = [('url/', manifest(n, branch)) for n, branch in
            [(1201, 'dev'), (1200, 'dev'), (1199, 'topic'), (1198, 'dev')]]
    monkeypatch.setattr(agent, 'published_builds', lambda: iter(rows))
    s = SimpleNamespace(top=tmp_path, request={'source_build': '1190', 'target_build': '1200'})
    assert agent.invalid_candidate(s)[1]['build']['number'] == 1201


@pytest.mark.parametrize('source,target', [('1200', '1200'), ('1201', '1200'), ('bad', '1200'), ('1199', None)])
def test_invalid_build_pairs_fail_before_remote_mutation(tmp_path, source, target):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None))
    with pytest.raises(ValueError):
        UserUpdateScenario(context, source, target)


def test_nonzero_update_still_records_changed_clone_for_cleanup(tmp_path):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
                              network={'username': 'user'}, remote='/var/tmp/fone-test', reporting=None)
    scenario = UserUpdateScenario(context, '1199', '1200')
    scenario._probe = Mock(return_value={'command': {'returncode': 1},
                                        'target': {'name': scenario.request['token'], 'subvolume': {'UUID': 'changed'}}})
    scenario.update()
    assert scenario.request['target_uuid'] == 'changed'
    assert scenario.target['subvolume']['UUID'] == 'changed'


def test_new_profile_gets_helper_files_before_its_first_observation(tmp_path):
    # A root without the files (a new profile after its handover) refuses the first run;
    # the three files are delivered and the observation runs. Later probes upload nothing.
    shell = ScenarioShell(reply=lambda launch, input, label: (0, PASSED))
    scenario = UserUpdateScenario(runner_context(tmp_path, shell), '1199', '1200')
    assert scenario._probe('observe') == {'seen': True}
    assert [call.kind for call in shell.calls] == ['run', 'upload', 'upload', 'upload', 'run']
    assert [call.options['path'] for call in shell.uploads()] == [
        SCENARIOS_DIR + '/' + name for name in DELIVERED]
    scenario._probe('observe')
    assert [call.kind for call in shell.calls[5:]] == ['run']


def test_finalizer_runs_on_product_assertion_failure(monkeypatch, tmp_path):
    from fone_testing.domains.profiles import user_update
    context = SimpleNamespace(deadline=100, known_hosts=tmp_path / 'hosts',
                              shell=SimpleNamespace(run=Mock()), dut=SimpleNamespace(scenarios=Mock()))
    scenario = SimpleNamespace(begin=Mock(), restore=Mock(), old_hosts=context.known_hosts,
                               units=['fone-user-update-owned.service'], step=lambda _: nullcontext())
    monkeypatch.setattr(user_update, 'UserUpdateScenario', lambda *args: scenario)
    with pytest.raises(AssertionError, match='product failed'):
        with user_update.user_update_scenario(context, '1199', '1200'):
            raise AssertionError('product failed')
    scenario.restore.assert_called_once()
    context.dut.scenarios.remove.assert_called_once_with('user_update', label='user-update-remove-probes',
                                                         requests=scenario.units)
    context.shell.run.assert_not_called()
    assert context.deadline == 100


@pytest.mark.parametrize('modified', [False, True])
def test_cleanup_restores_only_byte_identical_original_boot_entry_names(agent, monkeypatch, tmp_path, modified):
    entries = tmp_path / 'boot/loader/entries'
    entries.mkdir(parents=True)
    original_name = 'desktop+2-1.conf'
    spent = entries / 'desktop+1-2.conf'
    original = b'linux /kernel\noptions rootflags=subvol=@Original\n'
    spent.write_bytes(original + (b'changed\n' if modified else b''))
    monkeypatch.setattr(agent, 'LOCK', str(tmp_path / 'writers.lock'))
    monkeypatch.setattr(agent.profile, 'cleanup', lambda _, **__: {})
    monkeypatch.setattr(agent, 'require_original', lambda _: None)
    monkeypatch.setattr(agent, 'verify_cleanup', lambda *_: None)
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'absent-home-fixture')
    scenario = SimpleNamespace(sentinel=tmp_path / 'sentinel', top=tmp_path, origin=tmp_path / '@Original', name='@Desktop_FoTest_' + 'a' * 32, token='a' * 32,
        original={'entry_names': {original_name: hashlib.sha256(original).hexdigest()}, 'catalog': {}},
        request={'source_build': '1199', 'target_build': '1200'})
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    if modified:
        with pytest.raises(RuntimeError, match='unambiguously'):
            agent.cleanup(scenario)
        assert spent.exists() and not (entries / original_name).exists()
    else:
        result = agent.cleanup(scenario)
        assert (entries / original_name).read_bytes() == original and not spent.exists()
        assert result['home_fixture_removed']


def test_missing_release_is_bootstrapped_only_on_a_disposable_clone(agent, monkeypatch, tmp_path):
    request = {'token': 'a' * 32, 'kind': 'Desktop', 'source_build': '1199', 'target_build': '1200',
               'original': {'source': '@stock-snapshots/@Desktop_1199_stock',
                            'bootstrap_source': '@stock-snapshots/@Desktop_1100_stock', 'name': '@Desktop', 'catalog': {}}}
    s = agent.profile.Scenario(request, {'fsroot': '/@Desktop'}, tmp_path)
    (s.origin / 'etc').mkdir(parents=True)
    calls = []
    def create(scenario, *, preserve_sentinel=False):
        calls.append(('create', scenario.original['source']))
        scenario.sentinel.parent.mkdir(parents=True, exist_ok=True)
        if preserve_sentinel:
            assert scenario.sentinel.read_text() == 'original-' + scenario.token + '\n'
        else:
            assert not scenario.sentinel.exists()
            scenario.sentinel.write_text('original-' + scenario.token + '\n')
    def output(argv, **kwargs):
        calls.append(tuple(argv))
        if argv[0] == 'update-profile':
            assert argv[-2:] == ['1199', s.name]
            assert s.original['source'] == '@stock-snapshots/@Desktop_1199_stock'
    monkeypatch.setattr(agent.profile, 'create', create)
    monkeypatch.setattr(agent.profile, 'output', output)
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    release = {'build': '1199', 'subvolume': {'UUID': 'release'}}
    monkeypatch.setattr(agent, 'source_stock', lambda *_: release)
    monkeypatch.setattr(agent, 'describe', lambda _: {'subvolume': {'UUID': 'fresh-clone', 'Parent UUID': 'release'}})
    assert agent.create(s)['source_stock'] == release
    assert calls == [('create', request['original']['bootstrap_source']),
                     ('update-profile', '--progress', '--force', '1199', s.name),
                     ('delete-profile', '-y', s.name), ('create', request['original']['source'])]


def test_updater_cannot_prune_an_unreferenced_preexisting_stock(agent, monkeypatch, scenario):
    stocks = [scenario.top / '@stock-snapshots' / f'@Desktop_{build}_stock' for build in ('1100', '1190', '1200')]
    for path in stocks:
        path.mkdir(parents=True)
        (path / 'identity').write_text(path.name)
    scenario.original.update(source=str(stocks[1].relative_to(scenario.top)),
                             catalog={str(p.relative_to(scenario.top)): {'uuid': p.name} for p in stocks})
    def create_profile(source, name):
        directory = scenario.top / name / 'etc'
        directory.mkdir(parents=True)
        (directory / 'profile_origin').write_text('origin_stock_name=' + Path(source).name + '\n')
    def output(argv, **_):
        if argv[0] == 'create-profile': create_profile(argv[-2], argv[-1])
        return 'ro=true'
    monkeypatch.setattr(agent.profile, 'output', output)
    monkeypatch.setattr(agent.profile, 'create', lambda s: create_profile(s.original['source'], s.name))
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'source_stock', lambda *_: {'subvolume': {'UUID': 'release'}})
    monkeypatch.setattr(agent, 'describe', lambda p: {'build': '1200', 'subvolume': {'UUID': p.name, 'Parent UUID': 'release'}})
    monkeypatch.setattr(agent.profile, 'require_booted_clone', lambda _: None)
    monkeypatch.setattr(agent, 'observation', lambda _: {})
    def updater(*_, **__):
        used = {p.read_text().strip().split('_')[-2] for p in scenario.top.glob('@*/etc/profile_origin')}
        for p in stocks:
            if p.name.split('_')[-2] not in used: shutil.rmtree(p)
        return {'returncode': 0, 'stdout': '', 'stderr': ''}
    monkeypatch.setattr(agent.profile, 'run_command', updater)
    agent.create(scenario)
    agent.update(scenario)
    assert all(p.is_dir() for p in stocks), 'Updater pruned a pre-existing stock'
    assert all((p / 'identity').read_text() == p.name for p in stocks)


@pytest.mark.parametrize('source_present', [True, False])
def test_desktop_fixture_restores_original_shared_home_bytes_and_mode(agent, monkeypatch, scenario, tmp_path, source_present):
    home = tmp_path / 'home'
    home.mkdir()
    config = home / '.config/kdeglobals'
    if source_present:
        config.parent.mkdir()
        config.write_bytes(b'[KDE]\nSingleClick=false\nOther=keep\n')
        config.chmod(0o640)
    original = config.read_bytes() if source_present else None
    monkeypatch.setattr(agent, 'home_file', lambda _: home / 'owned-fixture.txt')
    agent.write_state(scenario, {})
    def write_setting(argv, **_):
        config.parent.mkdir(exist_ok=True)
        config.write_bytes(b'[KDE]\nSingleClick=true\n')
    monkeypatch.setattr(agent.profile, 'output', write_setting)
    agent.seed_desktop(scenario)
    assert b'SingleClick=true' in config.read_bytes()
    assert agent.restore_desktop(scenario)
    if source_present:
        assert config.read_bytes() == original
        assert config.stat().st_mode & 0o777 == 0o640
        assert config.stat().st_uid == os.getuid()
    else:
        assert not config.exists()
        assert not config.parent.exists()


def test_windows_password_transport_is_rejected_before_mutation(tmp_path):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host='192.0.2.1'),
        network={'username': 'user'}, remote='/var/tmp/fone-test', reporting=None,
        shell=SimpleNamespace(plink='plink.exe'))
    with pytest.raises(Exception, match='Windows password/PuTTY is unsupported'):
        UserUpdateScenario(context, '1190', '1200')


def test_shortened_host_budget_never_launches_a_remote_updater(tmp_path):
    shell = SimpleNamespace(upload=Mock(), run=Mock(return_value=SimpleNamespace(
        returncode=0, stdout=PASSED)))
    context = runner_context(tmp_path, shell)
    context.remaining = lambda limit: min(limit, 500)
    s = UserUpdateScenario(context, '1190', '1200')
    with pytest.raises(Exception, match='full user-update probe'):
        s._probe('update')
    shell.run.assert_not_called();shell.upload.assert_not_called()
    assert not s.pending and not s.units


def test_expired_case_keeps_cleanup_allowance_until_probe_removal(monkeypatch, tmp_path):
    from fone_testing.domains.profiles import user_update
    context = SimpleNamespace(deadline=100, known_hosts=tmp_path / 'hosts')
    removed = []
    def remove(*_, **__):
        assert context.deadline > time.time() + 15
        removed.append(True)
    context.dut = SimpleNamespace(scenarios=SimpleNamespace(remove=remove))
    scenario = SimpleNamespace(begin=Mock(), restore=Mock(), old_hosts=context.known_hosts,
                               units=[], step=lambda _: nullcontext())
    monkeypatch.setattr(user_update, 'UserUpdateScenario', lambda *args: scenario)
    with pytest.raises(AssertionError, match='original failure'):
        with user_update.user_update_scenario(context, '1190', '1200'):
            raise AssertionError('original failure')
    assert context.deadline == 100 and removed == [True]


@pytest.mark.parametrize('fault', ['missing-setting', 'missing-connection'])
def test_persistence_cannot_pass_on_empty_or_default_reference_values(fault):
    from tests.product.profiles.test_user_update import verify_persistence
    value = {'home_sha256': 'digest', 'config': {}, 'desktop_single_click': 'true',
             'runtime': {'hostname': 'same', 'profile': {'machine_id': 'same'}},
             'connections': {'owned.nmconnection': 'digest'}, 'active_wifi': [], 'saved_connection_uuid': 'uuid'}
    if fault == 'missing-setting': value['desktop_single_click'] = 'false'
    else: value['connections'] = {}
    with pytest.raises(AssertionError):
        verify_persistence(value, value, SimpleNamespace(step=lambda _: nullcontext()))


def rootfs_manifest(number, branch='dev'):
    return {'build': {'number': number}, 'sourcestamps': [{'codebase': 'buildscripts', 'branch': branch}],
            'files': [{'path': f'{kind}_{number}_stock{suffix}_pack.zst'}
                      for kind, suffix in [('Minimal', ''), ('Desktop', '_inc')]]}


@pytest.mark.parametrize('order', [(1199, 1200, 1198), (1198, 1200, 1199)])
def test_candidate_selection_is_independent_of_manifest_mtime_order(agent, monkeypatch, scenario, order):
    stocks = scenario.top / '@stock-snapshots'
    stocks.mkdir()
    (stocks / '@Minimal_1200_stock').mkdir()
    (stocks / '@Desktop_1200_stock').mkdir()
    monkeypatch.setattr(agent, 'published_builds', lambda: iter([('url/', rootfs_manifest(n)) for n in order]))
    assert agent.invalid_candidate(scenario)[1]['build']['number'] == 1199


def test_pinned_target_remains_selectable_beyond_sixty_newer_directories(agent, monkeypatch, scenario):
    rows = [{'name': f'build{i}/', 'mtime': i} for i in range(70)]
    def metadata(url):
        if url == agent.SERVER + 'manifest.json': return {'directories': rows}
        index = int(url.split('/build')[1].split('/')[0])
        return rootfs_manifest(1200 if index == 0 else 1000 + index)
    monkeypatch.setattr(agent, 'metadata', metadata)
    assert agent.invalid_candidate(scenario)[1]['build']['number'] == 1200


def test_failed_rejection_probe_still_cleans_stocks_of_its_actual_alternate_build(agent, monkeypatch, scenario, tmp_path):
    payload = b'published payload'
    pack = {'path': 'Minimal_1198_stock_pack.zst', 'size': len(payload),
            'sha256': hashlib.sha256(payload).hexdigest()}
    manifest = {'build': {'number': 1198, 'timestamp': 'now'}, 'files': [pack]}
    partial = scenario.top / '@stock-snapshots/@Minimal_1198_stock'
    monkeypatch.setattr(agent.profile, 'require_booted_clone', lambda _: None)
    monkeypatch.setattr(agent, 'invalid_candidate', lambda _: ('https://example.invalid/', manifest, pack))
    monkeypatch.setattr(agent, 'observation', lambda _: {})
    monkeypatch.setattr(agent.profile, 'output', lambda argv, **_: Path(argv[argv.index('-o') + 1]).write_bytes(payload))
    def updater(*_, **__):
        assert agent.read_state(scenario)['rejection_build'] == '1198'
        partial.mkdir(parents=True)
        raise RuntimeError('probe failed before returning a receipt')
    monkeypatch.setattr(agent.profile, 'run_command', updater)
    with pytest.raises(RuntimeError, match='before returning'):
        agent.reject(scenario)
    scenario.original['entry_names'] = {}
    (scenario.top / 'boot/loader/entries').mkdir(parents=True)
    monkeypatch.setattr(agent, 'LOCK', str(tmp_path / 'writer.lock'))
    monkeypatch.setattr(agent.profile, 'cleanup', lambda _, **__: {})
    monkeypatch.setattr(agent, 'require_original', lambda _: None)
    monkeypatch.setattr(agent, 'verify_cleanup', lambda *_: None)
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {str(p.relative_to(scenario.top)): {}
                                                           for p in partial.parent.iterdir()})
    monkeypatch.setattr(agent.profile, 'output', lambda argv, **_: shutil.rmtree(scenario.top / argv[-1]))
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'absent-fixture')
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    assert agent.cleanup(scenario)['catalog'] == {}
    assert not partial.exists()


def test_source_kernel_is_rejected_even_when_retained_in_the_updated_profile():
    from tests.product.profiles.test_user_update import verify_updated_boot
    root = {'UUID': 'updated'}
    booted = {'fstype': 'btrfs', 'uuid': 'filesystem', 'fsroot': '/@Clone', 'kernel': 'source-kernel',
              'profile': {'subvolume': root, 'release': {'BUILD_ID': '1200'}}}
    updated = {'target': {'name': '@Clone', 'subvolume': root, 'kernels': ['source-kernel', 'target-kernel']},
               'stock': {'build': '1200', 'kernels': ['target-kernel'], 'default_target': 'graphical.target'}}
    with pytest.raises(AssertionError, match='outside the selected golden base'):
        verify_updated_boot(booted, {'filesystem_uuid': 'filesystem'}, updated, '1200', {},
                            SimpleNamespace(step=lambda _: nullcontext()))


def test_successful_update_requests_a_new_kernel_boot_even_for_compatible_kernels(monkeypatch):
    from tests.product.profiles import test_user_update as product
    created = {'name': '@Clone', 'subvolume': {'UUID': 'source'}}
    target = {'name': '@Clone', 'subvolume': {'UUID': 'target', 'Parent UUID': 'stock'},
              'build': '1200', 'kernels': ['compatible-kernel'], 'default_target': 'graphical.target'}
    boot_calls = []
    def boot(name, subvolume, *, cold=False):
        boot_calls.append(cold)
        return {'profile': {'release': {'BUILD_ID': '1200'}}, 'kernel': 'compatible-kernel',
                'boot_id': 'new-kernel-boot' if cold else 'before',
                'ssh_active': 'active', 'default_target_active': 'active'}
    updated = {'command': {'returncode': 0}, 'target': target,
               'stock': {'build': '1200', 'kernels': ['compatible-kernel'], 'default_target': 'graphical.target'},
               'observation': {'catalog': {'@stock-snapshots/@Desktop_1200_stock': {'uuid': 'stock'}}}}
    scenario = SimpleNamespace(create=lambda: created, boot=boot, original={'update_guard': {}},
        snapshot=lambda: {'observation': {'runtime': {'boot_id': 'before'}, 'active_wifi': []}}, update=lambda: updated,
        observe=lambda **_: {}, restored={'home_fixture_removed': True, 'desktop_restored': True, 'update_guard': {}})
    monkeypatch.setattr(product, 'active', Mock())
    monkeypatch.setattr(product, 'restored', Mock())
    monkeypatch.setattr(product, 'verify_persistence', Mock())
    dut = SimpleNamespace(profiles=SimpleNamespace(user_update=lambda *_: nullcontext(scenario)))
    product.TestUserUpdate().test_release_update_boot_and_persistence(
        dut, ('1190', '1200'), SimpleNamespace(step=lambda _: nullcontext()))
    assert boot_calls == [False, True]


def test_mismatched_passwd_home_is_rejected_before_shared_writes(agent, monkeypatch, tmp_path, scenario):
    home = tmp_path / 'home/user'
    home.mkdir(parents=True)
    monkeypatch.setattr(agent.profile, 'ROOT', tmp_path)
    monkeypatch.setattr(agent.pwd if hasattr(agent, 'pwd') else __import__('pwd'), 'getpwnam',
                        lambda _: SimpleNamespace(pw_dir=str(tmp_path / 'actual-home')))
    with pytest.raises(RuntimeError, match='passwd home'):
        agent.home_file(scenario)
    assert not agent.state_path(scenario).exists()


def test_release_requery_failure_keeps_original_sentinel(agent, monkeypatch, scenario):
    scenario.original.update(source='@stock-snapshots/@Desktop_1190_stock', bootstrap_source='bootstrap')
    def initial_clone(s):
        s.sentinel.write_text('original-' + s.token + '\n')
    monkeypatch.setattr(agent.profile, 'create', initial_clone)
    monkeypatch.setattr(agent.profile, 'output', lambda *_, **__: '')
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    queries = Mock(side_effect=[{}, RuntimeError('source query failed')])
    monkeypatch.setattr(agent, 'source_stock', queries)
    with pytest.raises(RuntimeError, match='source query failed'):
        agent.create(scenario)
    assert scenario.sentinel.read_text() == 'original-' + scenario.token + '\n'


def test_pristine_clone_creation_reuses_only_verified_sentinel(agent, monkeypatch, scenario):
    scenario.original['source'] = 'release-stock'
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    monkeypatch.setattr(agent.profile, 'output', lambda *_, **__: '')
    monkeypatch.setattr(agent.profile, 'inspect', lambda *_: {})
    agent.profile.create(scenario, preserve_sentinel=True)
    assert scenario.sentinel.exists()
    scenario.sentinel.write_text('wrong')
    with pytest.raises(RuntimeError, match='sentinel'):
        agent.profile.create(scenario, preserve_sentinel=True)


def test_wrong_parent_with_matching_release_build_is_rejected(agent, monkeypatch, scenario):
    stock = scenario.top / '@stock-snapshots/@Desktop_1190_stock'
    stock.mkdir(parents=True)
    scenario.original['source'] = str(stock.relative_to(scenario.top))
    monkeypatch.setattr(agent.profile, 'create', lambda _: None)
    monkeypatch.setattr(agent, 'protect_stocks', lambda _: None)
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'source_stock', lambda *_: {'build': '1190', 'subvolume': {'UUID': 'release'}})
    monkeypatch.setattr(agent, 'describe', lambda _: {'build': '1190', 'subvolume': {
        'UUID': 'clone', 'Parent UUID': 'another-root'}})
    with pytest.raises(RuntimeError, match='does not descend'):
        agent.create(scenario)


@pytest.mark.parametrize('desktop_fails', [False, True])
def test_delete_failure_does_not_skip_shared_home_restore_or_erase_receipts(
        agent, monkeypatch, scenario, tmp_path, desktop_fails):
    scenario.original['subvolume'] = {'UUID': 'original'}
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    monkeypatch.setattr(agent.profile, 'subvolume', lambda _: {'UUID': 'original'})
    config = tmp_path / 'home/.config/kdeglobals'
    config.parent.mkdir(parents=True)
    config.write_bytes(b'original desktop')
    fixture = config.parent.parent / 'owned.txt'
    monkeypatch.setattr(agent, 'home_file', lambda _: fixture)
    monkeypatch.setattr(agent.profile, 'output', lambda *_, **__: config.write_bytes(b'modified'))
    agent.write_state(scenario, {})
    agent.seed_desktop(scenario)
    fixture.write_text('owned data')
    if desktop_fails:
        (agent.state_path(scenario) / 'kdeglobals.original').write_bytes(b'corrupted backup')
    deletion = Mock(side_effect=RuntimeError('delete failed'))
    monkeypatch.setattr(agent.profile, 'cleanup', deletion)
    with pytest.raises(RuntimeError, match='profiles: delete failed') as error:
        agent.cleanup(scenario)
    if desktop_fails:
        assert 'shared home:' in str(error.value)
    else:
        assert config.read_bytes() == b'original desktop'
        assert not fixture.exists()
    deletion.assert_called_once_with(scenario, preserve_sentinel=True)
    assert scenario.sentinel.exists()
    assert (agent.state_path(scenario) / 'state.json').exists()


def test_shared_home_restore_requires_exact_original_uuid(agent, monkeypatch, scenario):
    scenario.original['subvolume'] = {'UUID': 'original'}
    monkeypatch.setattr(agent.profile, 'subvolume', lambda _: {'UUID': 'replacement'})
    restore = Mock()
    monkeypatch.setattr(agent, 'restore_desktop', restore)
    with pytest.raises(RuntimeError, match='exact original'):
        agent.cleanup(scenario)
    restore.assert_not_called()


@pytest.mark.parametrize('fallback', [False, True])
def test_direct_recovery_retries_with_only_established_scenario_keys(monkeypatch, tmp_path, fallback):
    from fone_testing.domains.profiles import user_update
    from fone_testing.runtime.errors import ConnectionLost
    hosts, clone_hosts = tmp_path / 'hosts', tmp_path / 'clone_hosts'
    hosts.write_text('dut ssh-ed25519 original-key\n')
    clone_hosts.write_text('dut ssh-ed25519 clone-key\n')
    context = SimpleNamespace(known_hosts=clone_hosts, output=tmp_path, deadline=time.time() + 200,
        args=SimpleNamespace(dut_host='dut'), network={'username': 'user'}, remote='/var/tmp/owned', reporting=None, shell=SimpleNamespace())
    s = UserUpdateScenario(context, '1190', '1200')
    s.old_hosts = hosts
    s.hosts = {'original': hosts, 'clone': clone_hosts}
    s.original = {'name': '@Original', 'name_new': '@Owned', 'filesystem_uuid': 'fs', 'subvolume': {'UUID': 'original'}}
    active = {'fsroot': '/@Original' if fallback else '/@Owned', 'uuid': 'fs',
        'origin_sentinel': 'original-' + s.request['token'] + '\n',
        'profile': {'subvolume': {'UUID': 'original' if fallback else 'clone'}}}
    calls = []
    def probe(action):
        assert context.ssh_strict_host_keys is True
        assert 'original-key' in context.known_hosts.read_text()
        assert 'clone-key' in context.known_hosts.read_text()
        calls.append(action)
        if len(calls) == 1:
            raise ConnectionLost('boot still in progress')
        return active
    monkeypatch.setattr(s, '_probe', probe)
    monkeypatch.setattr(user_update.time, 'sleep', lambda _: None)
    assert s._recover_runtime() == active
    assert calls == ['runtime', 'runtime']
    assert context.ssh_strict_host_keys is False
    active['fsroot'] = '/@Unrelated'
    with pytest.raises(Exception, match='outside this user-update scenario'):
        s._recover_runtime()


def test_recovery_ssh_rejects_unknown_host_keys(tmp_path):
    from fone_testing.infrastructure.transports.commands import Ssh
    context = SimpleNamespace(network={'username': 'user', 'address': 'dut'}, known_hosts=tmp_path / 'keys',
                              ssh_strict_host_keys=True)
    assert 'StrictHostKeyChecking=yes' in Ssh(context)._argv('true')


@pytest.mark.parametrize('action', ['create', 'seed', 'update', 'reject'])
def test_disconnected_writer_is_drained_before_restore_can_boot(tmp_path, monkeypatch, action):
    from fone_testing.runtime.errors import ConnectionLost
    calls = []
    def run(argv, label, **kwargs):
        if label == 'user-update-' + action:
            calls.append('launch')
            assert '--property=KillMode=control-group' in argv
            assert '--property=TimeoutStopSec=10s' in argv
            assert any('ExecCondition=/usr/bin/test ! -e /run/' in x for x in argv)
            raise ConnectionLost('lost SSH while child keeps writing')
        if label == 'user-update-drain-writer':
            calls.append('drained')
            return SimpleNamespace(returncode=0, stdout=b'{"status":"passed","value":{"stopped":true}}')
        raise AssertionError(label)
    context = runner_context(tmp_path, SimpleNamespace(upload=Mock(), run=run))
    s = UserUpdateScenario(context, '1190', '1200')
    s.last = {'boot_id': '00000000-0000-0000-0000-000000000001'}
    s.original = {'name': '@Original', 'name_new': '@Owned', 'subvolume': {'UUID': 'original'},
                  'guard': {}, 'catalog': {}, 'entries': {}}
    s.mutated = True
    with pytest.raises(ConnectionLost):
        s._probe(action)
    assert len(s.pending) == 1
    monkeypatch.setattr(s, '_drain_pending', s._stop_pending)
    monkeypatch.setattr(s, '_rediscover', lambda: None)
    monkeypatch.setattr(s, '_recover_runtime', lambda: {'profile': {'subvolume': {'UUID': 'clone'}}})
    def boot(*_):
        assert not s.pending
        calls.append('boot')
        return {'origin_sentinel': 'original-' + s.request['token'] + '\n'}
    monkeypatch.setattr(s, 'boot', boot)
    monkeypatch.setattr(s, '_probe', lambda name: {'guard': {}, 'catalog': {}, 'entries': {}} if name == 'cleanup' else None)
    s.restore()
    assert calls == ['launch', 'drained', 'boot']


def test_unconfirmed_remote_writer_blocks_boot_and_cleanup(tmp_path, monkeypatch):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None,
        shell=SimpleNamespace(run=lambda *_, **__: SimpleNamespace(returncode=1,
            stdout=b'{"status":"failed","error":"cgroup still populated"}')))
    s = UserUpdateScenario(context, '1190', '1200')
    s.mutated = True
    s.pending['owned.service'] = 'boot'
    monkeypatch.setattr(s, '_drain_pending', s._stop_pending)
    monkeypatch.setattr(s, '_rediscover', lambda: None)
    monkeypatch.setattr(s, '_recover_runtime', lambda: {})
    boot, cleanup = Mock(), Mock()
    monkeypatch.setattr(s, 'boot', boot)
    monkeypatch.setattr(s, '_probe', cleanup)
    with pytest.raises(Exception, match='Cannot confirm'):
        s.restore()
    boot.assert_not_called()
    cleanup.assert_not_called()
    assert s.pending


@pytest.mark.parametrize('kind', ['update', 'boot'])
def test_control_fences_late_launch_and_checks_descendants_after_stop(monkeypatch, tmp_path, kind):
    spec = importlib.util.spec_from_file_location('update_control', AGENTS_ROOT / 'user_update_control.py')
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    monkeypatch.setattr(control, 'Path', lambda p: tmp_path / p.lstrip('/'))
    unit = 'fone-user-' + kind + '-' + 'a' * 32 + '-' + 'b' * 32 + '.service'
    boot = '00000000-0000-0000-0000-000000000001'
    for name, value in [('proc/sys/kernel/random/boot_id', boot), ('sys/fs/cgroup/cgroup.controllers', 'cpu')]:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value)
    (tmp_path / 'run').mkdir()
    events = tmp_path / 'sys/fs/cgroup/system.slice' / unit / 'cgroup.events'
    events.parent.mkdir(parents=True)
    events.write_text('populated 1\n')  # A setsid child can outlive the agent's MainPID.
    def systemctl(argv, **kwargs):
        assert (tmp_path / 'run' / (unit + '.cancelled')).exists(), 'Fence must precede stop'
        return SimpleNamespace(stdout=b'LoadState=not-found\nActiveState=inactive\nMainPID=0\nControlPID=0\nJob=\n')
    monkeypatch.setattr(control.subprocess, 'run', systemctl)
    with pytest.raises(RuntimeError, match='still has processes'):
        control.stop(unit, boot)
    events.write_text('populated 0\n')
    assert control.stop(unit, boot)['stopped']
    assert (tmp_path / 'run' / (unit + '.cancelled')).exists()
    assert control.stop(unit, '00000000-0000-0000-0000-000000000002')['new_kernel']


def test_cleanup_allowance_covers_every_owned_deletion(agent, monkeypatch, scenario):
    monkeypatch.setattr(agent, 'require_original', lambda _: None)
    monkeypatch.setattr(agent, 'verify_cleanup', lambda *_: None)
    names = {scenario.name + '_keep_' + str(n): {} for n in range(5)}
    names.update({scenario.name: {}, scenario.name + '_old_1': {},
                  '@snapshots/' + scenario.name + '_123_fone-' + scenario.token: {},
                  '@stock-snapshots/@Desktop_1200_stock': {}})
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: names)
    plan = agent.cleanup_plan(scenario)
    assert len(plan['owned']) == 8 and len(plan['stocks']) == 1
    assert plan['budget'] == 180 + 9 * agent.profile.SLOW
    assert plan['budget'] > 5 * 40 + 180
    scenario.request['cleanup_plan'] = plan
    names[scenario.name + '_keep_9999'] = {}
    restore = Mock(return_value=True)
    monkeypatch.setattr(agent, 'restore_desktop', restore)
    monkeypatch.setattr(agent, 'home_file', lambda _: scenario.top / 'fixture')
    with pytest.raises(RuntimeError, match='workload changed'):
        agent.cleanup(scenario)
    restore.assert_called_once_with(scenario)


def test_host_cleanup_timeout_includes_planned_work_and_drain(tmp_path, monkeypatch):
    calls = []
    def run(argv, label, **kwargs):
        calls.append((label, kwargs['timeout']))
        if label == 'user-update-cleanup_plan':
            return SimpleNamespace(returncode=0, stdout=b'{"status":"passed","value":{"budget":630,"owned":[],"stocks":[]},'
                                                        b'"error":null,"diagnostics":{},"steps":[]}')
        if label == 'user-update-cleanup':
            assert context.deadline > time.time() + 759
            assert '--property=RuntimeMaxSec=660' in argv
            return SimpleNamespace(returncode=0, stdout=PASSED)
        return SimpleNamespace(returncode=0, stdout=b'{"status":"passed","value":{"stopped":true}}')
    context = runner_context(tmp_path, SimpleNamespace(upload=Mock(), run=run), deadline=time.time() + 1)
    s = UserUpdateScenario(context, '1190', '1200')
    s.last = {'boot_id': '00000000-0000-0000-0000-000000000001'}
    s._probe('cleanup')
    assert ('user-update-cleanup', 670) in calls
    assert ('user-update-drain-writer', 55) in calls


def test_cleanup_disconnect_drains_writer_before_finalizer_removes_helpers(monkeypatch, tmp_path):
    from fone_testing.domains.profiles import user_update
    from fone_testing.runtime.errors import ConnectionLost
    calls = []
    context = SimpleNamespace(deadline=100, known_hosts=tmp_path / 'hosts',
        dut=SimpleNamespace(scenarios=SimpleNamespace(remove=lambda *_, **__: calls.append('remove-probes'))))
    pending = {'cleanup': 'boot'}
    def drain():
        assert context.deadline > time.time() + 170
        calls.append('drain-cleanup')
        pending.clear()
    s = SimpleNamespace(begin=Mock(), restore=Mock(side_effect=ConnectionLost('cleanup disconnected')),
        old_hosts=context.known_hosts, units=['cleanup'], step=lambda _: nullcontext(),
        pending=pending, _drain_pending=drain)
    monkeypatch.setattr(user_update, 'UserUpdateScenario', lambda *args: s)
    with pytest.raises(ConnectionLost, match='cleanup disconnected'):
        with user_update.user_update_scenario(context, '1190', '1200'):
            pass
    assert calls == ['drain-cleanup', 'remove-probes']
    assert context.deadline == 100


def test_cleanup_catalog_mismatch_retains_recovery_receipts(agent, monkeypatch, scenario, tmp_path):
    scenario.original.update(subvolume={'UUID': 'original'}, entry_names={}, guard={}, entries=[], update_guard={})
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    agent.write_state(scenario, {})
    monkeypatch.setattr(agent.profile, 'subvolume', lambda _: scenario.original['subvolume'])
    monkeypatch.setattr(agent.profile, 'cleanup', lambda *_, **__: {'guard': {'changed': True}, 'entries': []})
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    monkeypatch.setattr(agent, 'LOCK', str(tmp_path / 'lock'))
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'fixture')
    with pytest.raises(RuntimeError, match='Protected state differs'):
        agent.cleanup(scenario)
    assert scenario.sentinel.exists()
    assert (agent.state_path(scenario) / 'state.json').exists()


def test_prelaunch_create_failure_preserves_original_error_without_restoring(tmp_path):
    # A delivery is no longer before the launch: the guard's refusal and the upload happen
    # inside the writer's runner call, after ownership is recorded (see
    # test_lost_transport_leaves_the_writer_for_the_case_drain). The budget check stays before it.
    context = runner_context(tmp_path, SimpleNamespace(upload=Mock(), run=Mock()))
    context.remaining = lambda n: 1
    s = UserUpdateScenario(context, '1190', '1200')
    with pytest.raises(Exception, match='full user-update probe'):
        s.create()
    assert s.mutated is False
    assert not s.pending
    assert s.restore() is None
    context.shell.run.assert_not_called();context.shell.upload.assert_not_called()


def test_rejection_observation_includes_boot_entries_for_missing_roots(agent, monkeypatch, scenario, tmp_path):
    entries = scenario.top / 'boot/loader/entries'
    entries.mkdir(parents=True)
    monkeypatch.setattr(agent.profile, 'runtime', lambda _: {'fsroot': '/@Original'})
    monkeypatch.setattr(agent.profile, 'profile_state', lambda *_: {})
    monkeypatch.setattr(agent.profile, 'output', lambda *_: '')
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'fixture')
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    before = agent.observation(scenario)
    (entries / 'orphan.conf').write_text('options rootflags=subvol=@RemovedRoot\nlinux /missing/vmlinuz\n')
    after = agent.observation(scenario)
    assert before['catalog'] == after['catalog'] == {}
    assert before['entries'] != after['entries']
    assert 'orphan.conf' in after['entries']


def test_orphan_left_by_delete_keeps_cleanup_receipts(agent, monkeypatch, scenario, tmp_path):
    scenario.original.update(subvolume={'UUID': 'original'}, entry_names={}, guard={}, entries=[], update_guard={})
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    agent.write_state(scenario, {})
    entries = scenario.top / 'boot/loader/entries'
    entries.mkdir(parents=True)
    (entries / 'test-clone-leftover.conf').write_text('options rootflags=subvol=' + scenario.name + '\n')
    monkeypatch.setattr(agent.profile, 'subvolume', lambda _: scenario.original['subvolume'])
    monkeypatch.setattr(agent.profile, 'cleanup', lambda *_, **__: {'guard': {}, 'entries': []})
    monkeypatch.setattr(agent.profile, 'inventory', lambda _: {})
    monkeypatch.setattr(agent, 'LOCK', str(tmp_path / 'lock'))
    monkeypatch.setattr(agent, 'connections', lambda _: {})
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'fixture')
    with pytest.raises(RuntimeError, match='Complete boot entry catalog differs'):
        agent.cleanup(scenario)
    assert scenario.sentinel.exists()
    assert (agent.state_path(scenario) / 'state.json').exists()


@pytest.mark.parametrize('reconnects', [True, False])
def test_persistence_observation_waits_for_baseline_wifi_but_is_bounded(monkeypatch, tmp_path, reconnects):
    from fone_testing.domains.profiles import user_update
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None, deadline=1000)
    s = UserUpdateScenario(context, '1190', '1200')
    clock = [0]
    monkeypatch.setattr(user_update.time, 'time', lambda: clock[0])
    monkeypatch.setattr(user_update.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    probe = Mock(side_effect=lambda _: {'active_wifi': ['saved'] if reconnects and clock[0] >= 4 else []})
    monkeypatch.setattr(s, '_probe', probe)
    value = s.observe(expected_wifi=['saved'])
    assert value['active_wifi'] == (['saved'] if reconnects else [])
    assert clock[0] == (4 if reconnects else 60)
    assert probe.call_count > 1


@pytest.mark.parametrize('times_out', [False, True])
def test_manifest_lookup_is_parallel_and_has_a_reserved_deadline(agent, monkeypatch, times_out):
    import threading
    lock = threading.Lock()
    live, peak = [0], [0]
    def metadata(url):
        if url == agent.SERVER + 'manifest.json':
            return {'directories': [{'name': f'build{i}/', 'mtime': i} for i in range(80)]}
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(.02)
        with lock: live[0] -= 1
        return rootfs_manifest(1200)
    monkeypatch.setattr(agent, 'metadata', metadata)
    monkeypatch.setattr(agent, 'CATALOG_BUDGET', .005 if times_out else 5)
    if times_out:
        with pytest.raises(RuntimeError, match='reserved time budget'):
            agent.published_builds()
    else:
        assert len(agent.published_builds()) == 80
    assert 1 < peak[0] <= 8
    assert live[0] == 0, 'No catalog fetch may survive the lookup'


def test_adjacent_installed_target_uses_independent_missing_build(agent, monkeypatch, scenario):
    scenario.request.update(source_build='1199', target_build='1200')
    stocks = scenario.top / '@stock-snapshots'
    stocks.mkdir()
    for kind in ('Desktop', 'Minimal'):
        (stocks / ('@' + kind + '_1200_stock')).mkdir()
    monkeypatch.setattr(agent, 'published_builds', lambda: [
        ('url/', rootfs_manifest(1200)), ('url/', rootfs_manifest(1201)), ('url/', rootfs_manifest(1202, 'other'))])
    _, manifest, _ = agent.invalid_candidate(scenario)
    assert manifest['build']['number'] == 1201
    agent.write_state(scenario, {'rejection_build': '1201'})
    name = '@stock-snapshots/@Minimal_1201_stock'
    assert agent.added_stocks(scenario, {name: {}}) == [name]


def test_existing_minimal_uses_missing_desktop_increment_package(agent, monkeypatch, scenario):
    stocks = scenario.top / '@stock-snapshots'
    stocks.mkdir()
    (stocks / '@Minimal_1200_stock').mkdir()
    monkeypatch.setattr(agent, 'published_builds', lambda: [('url/', rootfs_manifest(1200))])
    _, _, pack = agent.invalid_candidate(scenario)
    assert pack['path'] == 'Desktop_1200_stock_inc_pack.zst'


def test_managed_recovery_refreshes_failed_handover_network_without_reset(monkeypatch, tmp_path):
    from fone_testing.infrastructure.lab.client import Lab
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'name': 'dut0', 'state': 'unknown',
        'network': {'address': '192.0.2.2', 'username': 'user'}}]}))
    monkeypatch.setenv('FO_LEASE', str(lease))
    hosts = tmp_path / 'hosts'
    hosts.write_text('dut ssh-ed25519 known-key\n')
    context = SimpleNamespace(known_hosts=hosts, output=tmp_path, deadline=time.time() + 200,
        args=SimpleNamespace(dut_host=None), network={'username': 'user'}, remote='/var/tmp/test', reporting=None)
    s = UserUpdateScenario(context, '1190', '1200')
    lab = Lab(context)
    lab.switch_runtime = Mock(side_effect=AssertionError('May not reset before draining writers'))
    context.dut = SimpleNamespace(lab=lab)
    context.network = None  # Lab.switch_runtime clears this before a failed handover.
    s.pending['owned'] = 'boot'
    def drain():
        assert context.network == {'address': '192.0.2.2', 'username': 'user'}
        assert context.ssh_strict_host_keys is True
        s.pending.clear()
    monkeypatch.setattr(s, '_stop_pending', drain)
    s._trusted_recovery(s._stop_pending)
    assert not s.pending
    lab.switch_runtime.assert_not_called()


def test_boot_host_keys_are_pinned_before_any_handover(monkeypatch, tmp_path):
    from fone_testing.domains.profiles.lifecycle import ProfileScenario
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', output=tmp_path, deadline=time.time() + 200,
        args=SimpleNamespace(dut_host=None), network={'username': 'user'}, remote='/var/tmp/test', reporting=None)
    s = UserUpdateScenario(context, '1190', '1200')
    monkeypatch.setattr(s, '_probe', lambda action: {'subvolume_uuid': 'clone', 'host_keys': ['ssh-ed25519 YWJj']})
    def boot(self, name, subvolume, *, cold=False):
        assert self.hosts['clone'].read_text() == '* ssh-ed25519 YWJj\n'
        self._select_hosts(subvolume)
        assert context.ssh_strict_host_keys is True
        return {'default_target_active': 'active'}
    monkeypatch.setattr(ProfileScenario, 'boot', boot)
    s.boot('@Clone', {'UUID': 'clone'})
    s.hosts.clear()
    with pytest.raises(Exception, match='not pinned before handover'):
        s._select_hosts({'UUID': 'untrusted'})


def test_boot_key_probe_exports_only_public_keys_from_verified_root(agent, monkeypatch, scenario):
    scenario.original['subvolume'] = {'UUID': 'original'}
    scenario.request.update(boot_profile=scenario.name, boot_uuid='clone')
    ssh = scenario.target / 'etc/ssh'
    ssh.mkdir(parents=True)
    (ssh / 'ssh_host_ed25519_key').write_text('PRIVATE MUST STAY ON DUT')
    (ssh / 'ssh_host_ed25519_key.pub').write_text('ssh-ed25519 YWJj comment\n')
    monkeypatch.setattr(agent.profile, 'subvolume', lambda p: {'UUID': 'original' if p == scenario.origin else 'clone'})
    generate = Mock()
    monkeypatch.setattr(agent.profile, 'output', generate)
    value = agent.prepare_boot(scenario)
    assert value == {'subvolume_uuid': 'clone', 'host_keys': ['ssh-ed25519 YWJj']}
    generate.assert_called_once_with(['ssh-keygen', '-A', '-f', str(scenario.target)], timeout=agent.profile.SLOW)
    assert 'PRIVATE' not in json.dumps(value)
    scenario.request['boot_uuid'] = 'replacement'
    with pytest.raises(RuntimeError, match='identity changed'):
        agent.prepare_boot(scenario)


def test_queued_boot_is_fenced_and_drained_before_recovery_observes_original(tmp_path, monkeypatch):
    from fone_testing.runtime.errors import ConnectionLost
    events = []
    def run(argv, label, **kwargs):
        if label == 'request-profile-boot':
            assert len(s.pending) == 1
            assert '--on-active=2s' in argv
            assert any('ExecCondition=' in arg for arg in argv)
            events.append('timer-enqueued')
            raise ConnectionLost('lost before timer fires')
        assert label == 'user-update-drain-writer'
        events.append('timer-and-service-drained')
        return SimpleNamespace(returncode=0, stdout=b'{"status":"passed","value":{"stopped":true}}')
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None, shell=SimpleNamespace(run=run))
    s = UserUpdateScenario(context, '1190', '1200')
    s.mutated = True
    s.last = {'boot_id': 'boot'}
    s.original = {'name': '@Original', 'subvolume': {'UUID': 'original'}, 'guard': {}, 'catalog': {}, 'entries': {}}
    with pytest.raises(ConnectionLost):
        s._schedule_boot('@Owned', cold=False)
    assert next(iter(s.pending)).startswith('fone-user-boot-')
    monkeypatch.setattr(s, '_trusted_recovery', lambda work: work())
    monkeypatch.setattr(s, '_drain_pending', s._stop_pending)
    def runtime():
        assert not s.pending
        events.append('inspect-original')
        return {'profile': {'subvolume': {'UUID': 'original'}},
                'origin_sentinel': 'original-' + s.request['token'] + '\n'}
    monkeypatch.setattr(s, '_rediscover', lambda: None)
    monkeypatch.setattr(s, '_recover_runtime', runtime)
    monkeypatch.setattr(s, '_probe', lambda _: {'guard': {}, 'catalog': {}, 'entries': {}})
    s.restore()
    assert events == ['timer-enqueued', 'timer-and-service-drained', 'inspect-original']


def test_rediscovery_cannot_reset_before_pending_boot_is_drained(tmp_path, monkeypatch):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user', 'address': '192.0.2.1'}, remote='/var/tmp/test', reporting=None)
    s = UserUpdateScenario(context, '1190', '1200')
    s.original = {'network_link': {'ifname': 'eth0'}}
    events = []
    monkeypatch.setattr(s, '_drain_pending', lambda: events.append('drain'))
    def discover(network, link):
        events.append('console-network');return network
    context.dut = SimpleNamespace(lab=SimpleNamespace(discover_network=discover,
        switch_runtime=Mock(side_effect=AssertionError('No managed reset may be requested'))))
    s._rediscover()
    assert events == ['drain', 'console-network']


def test_failed_managed_state_can_recover_when_lease_temporarily_omits_network(monkeypatch, tmp_path):
    from fone_testing.infrastructure.lab.client import Lab
    lease = tmp_path / 'lease.json'
    lease.write_text(json.dumps({'duts': [{'name': 'dut0', 'state': 'unknown', 'network': None}]}))
    monkeypatch.setenv('FO_LEASE', str(lease))
    hosts = tmp_path / 'hosts'; hosts.write_text('dut ssh-ed25519 key\n')
    context = SimpleNamespace(known_hosts=hosts, output=tmp_path, deadline=time.time() + 120,
        args=SimpleNamespace(dut_host=None), network={'username': 'user', 'address': '192.0.2.1'},
        remote='/var/tmp/test', reporting=None)
    s = UserUpdateScenario(context, '1190', '1200')
    context.dut = SimpleNamespace(lab=Lab(context))
    context.network = None
    def inspect():
        assert context.network['address'] == '192.0.2.1'
        assert context.ssh_strict_host_keys is True
        return 'authenticated-runtime'
    assert s._trusted_recovery(inspect) == 'authenticated-runtime'


def test_begin_pins_original_public_keys_for_recovery_at_a_changed_address(tmp_path, monkeypatch):
    original_hosts = tmp_path / 'original_hosts'
    original_hosts.write_text('old-address ssh-ed25519 YWJj\n')
    context = SimpleNamespace(known_hosts=original_hosts, output=tmp_path, deadline=time.time() + 2000,
        args=SimpleNamespace(dut_host=None), network={'username': 'user'}, remote='/var/tmp/test',
        reporting=None, remaining=lambda n: n)
    s = UserUpdateScenario(context, '1190', '1200')
    original = {'subvolume': {'UUID': 'original'}, 'runtime': {'boot_id': 'boot'},
                'host_keys': ['ssh-ed25519 YWJj']}
    monkeypatch.setattr(s, '_probe', lambda _: original)
    s.begin()
    assert s.hosts['original'].read_text() == '* ssh-ed25519 YWJj\n'
    assert context.known_hosts == s.hosts['original']
    assert context.ssh_strict_host_keys is True
    assert s.old_hosts == original_hosts


@pytest.mark.parametrize('status', [404, 403])
def test_retired_catalog_manifest_does_not_hide_a_valid_pinned_build(agent, monkeypatch, scenario, status):
    def metadata(url):
        if url == agent.SERVER + 'manifest.json':
            return {'directories': [{'name': 'retired/', 'mtime': 2}, {'name': 'pinned/', 'mtime': 1}]}
        if '/retired/' in url:
            raise RuntimeError(f'curl exited 22: curl: (22) The requested URL returned error: {status}')
        return rootfs_manifest(1200)
    monkeypatch.setattr(agent, 'metadata', metadata)
    if status == 404:
        assert agent.invalid_candidate(scenario)[1]['build']['number'] == 1200
    else:
        with pytest.raises(RuntimeError, match='Cannot read published manifest'):
            agent.invalid_candidate(scenario)


def test_manifest_timeout_retries_without_reusing_a_partial_response(agent, monkeypatch):
    fetch = Mock(side_effect=[
        {'returncode': 28, 'stdout': '{"partial":', 'stderr': 'Operation timed out'},
        {'returncode': 0, 'stdout': '{"build":{"number":1200}}', 'stderr': ''},
    ])
    monkeypatch.setattr(agent.profile, 'run_command', fetch)
    pause = Mock()
    monkeypatch.setattr(agent.time, 'sleep', pause)
    assert agent.metadata('https://example.invalid/manifest.json') == {'build': {'number': 1200}}
    assert fetch.call_count == 2
    assert all(call.kwargs == {'timeout': 12, 'check': False} for call in fetch.call_args_list)
    pause.assert_called_once_with(1)


@pytest.mark.parametrize('code,stderr,attempts', [
    (28, 'Operation timed out', 3),
    (22, 'The requested URL returned error: 404', 1),
    (22, 'The requested URL returned error: 403', 1),
    (60, 'Certificate verification failed', 1),
])
def test_manifest_failures_remain_failures_after_bounded_retries(agent, monkeypatch, code, stderr, attempts):
    fetch = Mock(return_value={'returncode': code, 'stdout': '', 'stderr': stderr})
    monkeypatch.setattr(agent.profile, 'run_command', fetch)
    pause = Mock()
    monkeypatch.setattr(agent.time, 'sleep', pause)
    with pytest.raises(RuntimeError, match=f'curl exited {code}'):
        agent.metadata('https://example.invalid/manifest.json')
    assert fetch.call_count == attempts
    assert pause.call_count == attempts - 1


@pytest.mark.parametrize('kind', ['update', 'boot'])
def test_stale_boot_receipt_does_not_skip_a_current_writer(agent, monkeypatch, tmp_path, kind):
    spec = importlib.util.spec_from_file_location('update_control_stale', AGENTS_ROOT / 'user_update_control.py')
    control = importlib.util.module_from_spec(spec); spec.loader.exec_module(control)
    monkeypatch.setattr(control, 'Path', lambda p: tmp_path / p.lstrip('/'))
    unit = 'fone-user-' + kind + '-' + 'a' * 32 + '-' + 'b' * 32 + '.service'
    old, current = '00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000002'
    for name, value in [('proc/sys/kernel/random/boot_id', current), ('sys/fs/cgroup/cgroup.controllers', 'cpu')]:
        p = tmp_path / name;p.parent.mkdir(parents=True, exist_ok=True);p.write_text(value)
    (tmp_path / 'run').mkdir()
    events = tmp_path / 'sys/fs/cgroup/system.slice' / unit / 'cgroup.events'
    events.parent.mkdir(parents=True);events.write_text('populated 1\n')
    calls = []
    def systemctl(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout=b'LoadState=not-found\nActiveState=inactive\nMainPID=0\nControlPID=0\nJob=\n')
    monkeypatch.setattr(control.subprocess, 'run', systemctl)
    with pytest.raises(RuntimeError, match='still has processes'):
        control.stop(unit, old)
    assert any(argv[:2] == ['systemctl', 'stop'] for argv in calls)
    assert (tmp_path / 'run' / (unit + '.cancelled')).exists()
    events.write_text('populated 0\n')
    assert control.stop(unit, old)['new_kernel']


@pytest.mark.parametrize('missing', [False, True])
def test_seed_validates_exact_token_contents_after_snapshot(agent, monkeypatch, scenario, tmp_path, missing):
    expected = {'changed.conf': 'before-' + scenario.token + '\n',
                'removed.conf': 'keep-' + scenario.token + '\n', 'added.conf': None}
    observed = {k: None for k in expected} if missing else expected
    monkeypatch.setattr(agent.profile, 'seed', lambda _: {'snapshot': 'owned'})
    monkeypatch.setattr(agent.profile, 'profile_state', lambda *_: observed)
    desktop, nm = Mock(), Mock()
    monkeypatch.setattr(agent, 'seed_desktop', desktop)
    monkeypatch.setattr(agent.profile, 'output', nm)
    monkeypatch.setattr(agent, 'home_file', lambda _: tmp_path / 'fixture')
    monkeypatch.setattr(agent, 'observation', lambda _: {'config': observed})
    if missing:
        with pytest.raises(RuntimeError, match='exact seeded token'):
            agent.seed(scenario)
        desktop.assert_not_called();nm.assert_not_called()
        assert not (tmp_path / 'fixture').exists()
    else:
        assert agent.seed(scenario)['observation']['config'] == expected


def test_unconfirmed_shutdown_quarantines_shared_controller_before_next_case(monkeypatch, tmp_path):
    from fone_testing.domains.profiles import user_update
    from fone_testing.domains.profiles.lifecycle import ProfileScenario
    from fone_testing.infrastructure.lab.client import Lab
    from fone_testing.pytest_plugin.fixtures.runtime import suite
    from fone_testing.runtime.errors import Failure
    context = SimpleNamespace(deadline=100, known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None, commands=SimpleNamespace(run=Mock()),
        shell=SimpleNamespace(run=Mock()), _smoke_preparation=('linux', 'linux'), prepare=Mock(),
        dut=SimpleNamespace(scenarios=Mock()))
    pending = {'writer': 'boot'}
    owner = SimpleNamespace(begin=Mock(), restore=Mock(side_effect=Failure('writer still active')),
        _drain_pending=Mock(side_effect=Failure('cannot confirm shutdown')), pending=pending,
        old_hosts=context.known_hosts, units=['writer'], step=lambda _: nullcontext())
    actual = user_update.UserUpdateScenario
    monkeypatch.setattr(user_update, 'UserUpdateScenario', lambda *args: owner)
    with pytest.raises(Failure, match='cannot confirm shutdown'):
        with user_update.user_update_scenario(context, '1190', '1200'):
            pass
    assert context.quarantined
    assert context.user_update_recovery is owner and owner.pending
    context.shell.run.assert_not_called();context.dut.scenarios.remove.assert_not_called()
    with pytest.raises(Failure, match='quarantined'):
        actual(context, '1190', '1200')
    with pytest.raises(Failure, match='quarantined'):
        ProfileScenario(context, 'Desktop')
    with pytest.raises(Failure, match='quarantined'):
        Lab(context).switch_runtime('linux')
    with pytest.raises(pytest.exit.Exception):
        suite.__wrapped__(context, None)
    context.prepare.assert_not_called();context.commands.run.assert_not_called()


def test_preexisting_scenario_cannot_launch_after_shared_quarantine(tmp_path):
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host=None),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None,
        shell=SimpleNamespace(upload=Mock(), run=Mock()))
    s = UserUpdateScenario(context, '1190', '1200')
    context.quarantined = 'other writer shutdown unconfirmed'
    with pytest.raises(Exception, match='quarantined'):
        s._probe('update')
    context.shell.upload.assert_not_called();context.shell.run.assert_not_called()


@pytest.mark.parametrize('when', ['body', 'cleanup'])
def test_sigterm_unwinds_direct_case_drains_and_restores_before_exit(tmp_path, when):
    script = r"""
import os,signal,sys,time
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
from fone_testing.domains.profiles import user_update
root=Path(sys.argv[1]);when=sys.argv[2]
def event(text):
 with (root/'events').open('a') as f:f.write(text+'\n')
def prior(*_):event('prior-handler')
signal.signal(signal.SIGTERM,prior)
ctx=SimpleNamespace(deadline=time.time()+3600,known_hosts=root/'hosts',
 dut=SimpleNamespace(scenarios=SimpleNamespace(remove=lambda *_,**__:event('remove'))))
class Scenario:
 old_hosts=ctx.known_hosts;units=['writer'];pending={'writer':'boot'};mutated=True
 def step(self,*_):return nullcontext()
 def begin(self):event('begin')
 def restore(self):
  event('drain');self.pending.clear()
  if when=='cleanup':
   (root/'ready').write_text('ready')
   end=time.time()+4
   while not getattr(ctx,'user_update_interrupted',False) and time.time()<end:time.sleep(.01)
  os.kill(os.getpid(),signal.SIGTERM)  # Repeated TERM during cleanup must be ignored.
  event('restore')
user_update.UserUpdateScenario=lambda *_:Scenario()
try:
 with user_update.user_update_scenario(ctx,'1190','1200'):
  event('body')
  if when=='body':
   (root/'ready').write_text('ready');time.sleep(60)
except SystemExit:
 assert signal.getsignal(signal.SIGTERM) is prior
 assert ctx.user_update_interrupted and not ctx.user_update_cleanup_active
 assert ctx.deadline>time.time()+3000
 event('finished')
 raise
"""
    env = {**os.environ, 'PYTHONPATH': str(AGENTS_ROOT.parents[2])}
    process = subprocess.Popen([sys.executable, '-c', script, str(tmp_path), when], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        deadline = time.time() + 5
        while not (tmp_path / 'ready').exists() and process.poll() is None and time.time() < deadline:
            time.sleep(.01)
        assert (tmp_path / 'ready').exists()
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=5)
        assert process.returncode == 143, (stdout, stderr)
        assert (tmp_path / 'events').read_text().splitlines() == [
            'begin', 'body', 'drain', 'restore', 'remove', 'finished']
    finally:
        if process.poll() is None:
            process.kill();process.wait(timeout=5)


def test_preexisting_profile_cannot_boot_a_quarantined_controller(tmp_path):
    from fone_testing.domains.profiles.lifecycle import ProfileScenario
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', reporting=None, shell=SimpleNamespace(run=Mock()))
    s = ProfileScenario(context, 'Desktop')
    context.quarantined = 'writer shutdown unconfirmed'
    with pytest.raises(Exception, match='quarantined'):
        s.boot('@Owned', {'UUID': 'clone'})
    context.shell.run.assert_not_called()


def test_shared_home_restores_even_when_inventory_planning_fails(agent, monkeypatch, scenario, tmp_path):
    scenario.original['subvolume'] = {'UUID': 'original'}
    scenario.sentinel.write_text('original-' + scenario.token + '\n')
    monkeypatch.setattr(agent.profile, 'subvolume', lambda _: scenario.original['subvolume'])
    home = tmp_path / 'home';home.mkdir()
    config = home / '.config/kdeglobals';config.parent.mkdir();config.write_text('original bytes')
    fixture = home / 'owned';monkeypatch.setattr(agent, 'home_file', lambda _: fixture)
    agent.write_state(scenario, {})
    monkeypatch.setattr(agent.profile, 'output', lambda *_, **__: config.write_text('changed bytes'))
    agent.seed_desktop(scenario);fixture.write_text('owned data')
    inventory = Mock(side_effect=RuntimeError('inventory unavailable'))
    monkeypatch.setattr(agent.profile, 'inventory', inventory)
    assert agent.restore_home(scenario) == {'desktop_restored': True, 'home_fixture_removed': True}
    assert config.read_text() == 'original bytes' and not fixture.exists()
    inventory.assert_not_called()
    scenario.request['cleanup_plan'] = {'budget': 180}
    with pytest.raises(RuntimeError, match='inventory unavailable'):
        agent.cleanup(scenario)
    assert config.read_text() == 'original bytes'
    assert scenario.sentinel.exists() and agent.state_path(scenario).exists()


def test_domain_restores_home_before_cleanup_plan_query(tmp_path, monkeypatch):
    from fone_testing.runtime.errors import Failure
    context = SimpleNamespace(known_hosts=tmp_path / 'hosts', args=SimpleNamespace(dut_host='dut'),
        network={'username': 'user'}, remote='/var/tmp/test', reporting=None, shell=SimpleNamespace())
    s = UserUpdateScenario(context, '1190', '1200');s.mutated=True
    s.original={'name':'@Original','subvolume':{'UUID':'original'}}
    monkeypatch.setattr(s, '_drain_pending', lambda: None)
    monkeypatch.setattr(s, '_rediscover', lambda: None)
    monkeypatch.setattr(s, '_recover_runtime', lambda: {'profile':{'subvolume':{'UUID':'original'}},
        'origin_sentinel':'original-'+s.request['token']+'\n'})
    actual = s._probe;calls=[]
    def probe(action):
        calls.append(action)
        if action=='restore_home':return {'desktop_restored':True,'home_fixture_removed':True}
        if action=='cleanup_plan':raise Failure('planning failed')
        return actual(action)
    monkeypatch.setattr(s, '_probe', probe)
    with pytest.raises(Failure,match='planning failed'):s.restore()
    assert calls==['restore_home','cleanup','cleanup_plan']


def test_final_probe_removal_uses_original_pins_until_outer_finally(monkeypatch, tmp_path):
    from fone_testing.domains.profiles import user_update
    old = tmp_path / 'old_hosts';old.write_text('old-address ssh-ed25519 original-key\n')
    pinned = tmp_path / 'pinned';pinned.write_text('* ssh-ed25519 original-key\n')
    context = SimpleNamespace(known_hosts=old, output=tmp_path, deadline=time.time()+4000,
        args=SimpleNamespace(dut_host='new-address'), network={'username':'user','address':'new-address'},
        remote='/var/tmp/test', reporting=None, shell=SimpleNamespace())
    s=UserUpdateScenario(context,'1190','1200')
    s.original={'subvolume':{'UUID':'original'}};s.hosts['original']=pinned
    s.begin=Mock()
    def restore():
        s.restored={}
        context.known_hosts=old  # Even a caller changing this is repaired before the final SSH.
        context.ssh_strict_host_keys=True
    s.restore=restore
    removed=[]
    def remove(argv,label,**__):
        assert context.known_hosts==pinned
        assert context.ssh_strict_host_keys is True
        assert pinned.read_text().startswith('* ')
        removed.append((argv[:5],label))
    context.shell.run=remove
    context.dut=SimpleNamespace(scenarios=Scenarios(context))
    monkeypatch.setattr(user_update,'UserUpdateScenario',lambda *_:s)
    with user_update.user_update_scenario(context,'1190','1200'):pass
    assert removed==[(['sudo','-n','rm','-f','--'],'user-update-remove-probes')]
    assert context.known_hosts==old and context.ssh_strict_host_keys is False


def test_managed_boot_drains_via_console_before_dhcp_rediscovery(tmp_path, monkeypatch):
    events=[]
    context=SimpleNamespace(known_hosts=tmp_path/'hosts', args=SimpleNamespace(dut_host=None),
        network={'username':'user','address':'192.0.2.1','password':'private'},remote='/var/tmp/test',reporting=None)
    s=UserUpdateScenario(context,'1190','1200')
    unit='fone-user-boot-'+'a'*32+'-'+'b'*32+'.service';s.pending[unit]='boot'
    def console(source, network, timeout):
        assert unit in source and network['address']=='192.0.2.1'
        events.append('console-stop')
        return [{'unit':unit,'stopped':True}]
    s.original={'network_link':{'ifname':'eth0'}}
    def rediscover(network, link):
        assert not s.pending
        events.append('console-network')
        return {**network,'address':'192.0.2.2'}
    context.dut=SimpleNamespace(lab=SimpleNamespace(console_probe=console,discover_network=rediscover,
        switch_runtime=Mock(side_effect=AssertionError('No reset is permitted'))))
    monkeypatch.setattr(s,'_stop_pending',Mock(side_effect=AssertionError('Must not use stale SSH before draining')))
    s._rediscover()
    assert events==['console-stop','console-network']
    assert s.last_network['address']=='192.0.2.2'


def test_managed_readiness_failure_does_not_skip_original_home_restoration(monkeypatch,tmp_path):
    from fone_testing.runtime.errors import Failure
    context=SimpleNamespace(known_hosts=tmp_path/'hosts',args=SimpleNamespace(dut_host=None),
        network={'username':'user'},remote='/var/tmp/test',reporting=None)
    s=UserUpdateScenario(context,'1190','1200');s.mutated=True
    s.original={'name':'@Original','subvolume':{'UUID':'original'},'guard':{},'catalog':{},'entries':{}}
    monkeypatch.setattr(s,'_drain_pending',lambda:None)
    monkeypatch.setattr(s,'_rediscover',Mock(side_effect=Failure('state failed')))
    monkeypatch.setattr(s,'_recover_runtime',lambda:{'profile':{'subvolume':{'UUID':'original'}},
        'origin_sentinel':'original-'+s.request['token']+'\n'})
    calls=[]
    def probe(action):
        calls.append(action)
        return {'guard':{},'catalog':{},'entries':{},'desktop_restored':True,'home_fixture_removed':True}
    monkeypatch.setattr(s,'_probe',probe)
    with pytest.raises(Failure,match='Managed readiness failed'):
        s.restore()
    assert calls==['restore_home','cleanup']
    assert s.restored['desktop_restored'] and s.restored['home_fixture_removed']


def test_retry_cannot_launch_while_the_same_scenario_has_an_unconfirmed_writer(tmp_path):
    context=SimpleNamespace(known_hosts=tmp_path/'hosts',args=SimpleNamespace(dut_host=None),
        network={'username':'user'},remote='/var/tmp/test',reporting=None,
        shell=SimpleNamespace(run=Mock(),upload=Mock()))
    s=UserUpdateScenario(context,'1190','1200');s.pending['owned.service']='boot'
    with pytest.raises(Exception,match='Drain the pending'):
        s._probe('update')
    context.shell.run.assert_not_called();context.shell.upload.assert_not_called()


def test_console_discovered_address_is_not_replaced_by_a_stale_lease(monkeypatch,tmp_path):
    hosts=tmp_path/'hosts';hosts.write_text('* ssh-ed25519 original-key\n')
    context=SimpleNamespace(known_hosts=hosts,output=tmp_path,deadline=time.time()+120,
        args=SimpleNamespace(dut_host=None),network={'username':'user','address':'192.0.2.1'},
        remote='/var/tmp/test',reporting=None)
    s=UserUpdateScenario(context,'1190','1200');s.console_network=True
    s.last_network={**context.network,'address':'192.0.2.2'}
    def refresh():
        context.network={'username':'user','address':'192.0.2.1'};return context.network
    context.dut=SimpleNamespace(lab=SimpleNamespace(refresh_network=refresh))
    assert s._trusted_recovery(lambda:context.network['address'])=='192.0.2.2'


@pytest.mark.parametrize('found',[True,False])
def test_preflight_records_the_current_leased_network_interface(agent,monkeypatch,scenario,tmp_path,found):
    scenario.request.update(managed=True,ssh_address='192.0.2.2')
    real_path=Path
    monkeypatch.setattr(agent,'Path',lambda p:SimpleNamespace(is_file=lambda:True)
        if p=='/sys/fs/cgroup/cgroup.controllers' else real_path(p))
    monkeypatch.setattr(agent.shutil,'which',lambda _: '/usr/bin/tool')
    monkeypatch.setattr(agent.profile,'preflight',lambda _:{'source':'@stock-snapshots/@Desktop_1100_stock'})
    rows=[{'ifname':'wrong','address':'wrong','addr_info':[{'local':'192.168.1.2'}]},
          {'ifname':'eth0','address':'device-mac','addr_info':[{'local':'192.0.2.2' if found else '192.0.2.3'}]}]
    def ip_output(argv):
        assert argv == ['ip', '-j', 'address', 'show']  # -4 suppresses the link's MAC.
        return json.dumps(rows)
    monkeypatch.setattr(agent.profile,'output',ip_output)
    monkeypatch.setattr(agent,'public_host_keys',lambda _:['ssh-ed25519 YWJj'])
    monkeypatch.setattr(agent,'connections',lambda _: {})
    monkeypatch.setattr(agent,'entry_fingerprints',lambda _: {})
    monkeypatch.setattr(agent,'home_file',lambda _:tmp_path/'fixture')
    if found:
        assert agent.preflight(scenario)['network_link']=={'ifname':'eth0','address':'device-mac'}
    else:
        with pytest.raises(RuntimeError,match='identify the leased SSH'):
            agent.preflight(scenario)
    assert not scenario.sentinel.exists() and not agent.state_path(scenario).exists()


def drain_reply(argv, label, input):
    # The control program travels as source and names the unit and its recorded boot.
    assert label == 'user-update-drain-writer'
    assert argv[:5] == ['sudo', '-n', 'python3', '-B', '-c']
    assert argv[5] == (AGENTS_ROOT / 'user_update_control.py').read_text() and argv[7] == BOOT
    return 0, STOPPED


def writer_launch(unit, action, runtime):
    return ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=' + unit,
            '--property=Type=exec', '--property=Slice=system.slice', '--property=KillMode=control-group',
            '--property=SendSIGKILL=yes', '--property=TimeoutStopSec=10s', f'--property=RuntimeMaxSec={runtime}',
            '--property=ExecCondition=/usr/bin/test ! -e /run/' + unit + '.cancelled',
            'unshare', '--mount', '--propagation', 'private',
            'python3', '-B', SCENARIOS_DIR + '/user_update.py', action, SCENARIOS_DIR + '/' + unit + '.json']


def test_user_update_probes_launch_under_sudo_and_a_private_mount(tmp_path):
    shell = ScenarioShell(reply=lambda launch, input, label: (0, PASSED), handler=drain_reply)
    s = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    for action in ('observe', 'seed', 'create'):
        assert s._probe(action) == {'seen': True}
    guarded = [(call, split_guarded(call.argv)) for call in shell.runs() if split_guarded(call.argv)]
    assert [call.label for call, _ in guarded] == [
        'user-update-observe', 'user-update-observe', 'user-update-seed', 'user-update-create']
    for call, parts in guarded:
        assert call.argv[:5] == ['sudo', '-n', 'sh', '-c', SCENARIO_GUARD]
        # The request is the scenario's stdin (written to the unit's file by the guard), never argv.
        assert call.input == json.dumps(s.request).encode()
        assert json.dumps(s.request) not in json.dumps(call.argv)
    reader = guarded[0][1]
    assert reader.launch == ['unshare', '--mount', '--propagation', 'private', 'python3', '-B',
                             SCENARIOS_DIR + '/user_update.py', 'observe']
    assert reader.request_path is None and guarded[0][0].timeout == 90
    seed_unit, create_unit = s.units
    for (call, parts), unit, action, runtime, timeout in [(guarded[2], seed_unit, 'seed', 80, 90),
                                                           (guarded[3], create_unit, 'create', 1620, 1650)]:
        assert re.fullmatch('fone-user-update-' + s.request['token'] + '-[0-9a-f]{32}\\.service', unit)
        assert parts.launch == writer_launch(unit, action, runtime)
        assert parts.request_path == SCENARIOS_DIR + '/' + unit + '.json' and call.timeout == timeout
    # Every writer is followed by its drain; readers are not.
    assert [call.label for call in shell.runs()][2:] == [
        'user-update-seed', 'user-update-drain-writer', 'user-update-create', 'user-update-drain-writer']
    assert [call.argv[6] for call in shell.runs() if call.label == 'user-update-drain-writer'] == s.units
    assert not s.pending and s.mutated is True


class WriterShell:
    """Answers the writer's guarded calls from ``answers``, keeping the pending units at each launch."""

    def __init__(self, answers, upload_error=None, drain=STOPPED):
        self.answers, self.upload_error, self.drain = list(answers), upload_error, drain
        self.owner, self.events = None, []

    def upload(self, path, contents, label):
        self.events.append('upload')
        if self.upload_error is not None:
            raise self.upload_error

    def run(self, argv, label, timeout=60, input=None, check=True, **options):
        guarded = split_guarded(argv)
        if guarded is None:
            assert label == 'user-update-drain-writer'
            self.events.append('drain')
            return SimpleNamespace(returncode=0 if self.drain == STOPPED else 1, stdout=self.drain, stderr=b'')
        unit = guarded.request_path.rsplit('/', 1)[1].removesuffix('.json')
        self.events.append(('launch', unit in self.owner.pending))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        returncode, stdout = answer
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=b'')


@pytest.mark.parametrize(('answers', 'upload_error', 'error', 'events'), [
    ([(0, PASSED)], None, None, [('launch', True), 'drain']),
    ([(1, BOOM)], None, 'User update seed: boom', [('launch', True), 'drain']),
    ([(0, b'Traceback: not a reply\n')], None, 'not a JSON object', [('launch', True), 'drain']),
    ([(96, b'')], None, 'request file already exists', [('launch', True), 'drain']),
    ([(97, b''), (97, b'')], None, 'still not verified',
     [('launch', True), 'upload', 'upload', 'upload', ('launch', True), 'drain']),
    ([(97, b'')], Failure('user-update-seed: exit 1: upload refused'), 'upload refused',
     [('launch', True), 'upload', 'drain']),
], ids=['returned', 'failed', 'not-json', '96', 'second-97', 'failed-delivery'])
def test_writer_records_ownership_before_its_launch_and_drains_after(tmp_path, answers, upload_error, error, events):
    shell = WriterShell(answers, upload_error)
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    if error is None:
        assert s._probe('seed') == {'seen': True}
    else:
        with pytest.raises(Failure, match=error):
            s._probe('seed')
    assert shell.events == events
    assert not s.pending and len(s.units) == 1


@pytest.mark.parametrize(('answers', 'upload_error', 'error', 'launched'), [
    ([(96, b'')], None, 'request file already exists', False),
    ([(97, b''), (97, b'')], None, 'still not verified', False),
    ([(97, b'')], Failure('user-update-create: exit 1: upload refused'), 'upload refused', False),
    # The guard reached exec: the writer may have changed the root.
    ([(0, b'Traceback: not a reply\n')], None, 'not a JSON object', True),
    ([(1, BOOM)], None, 'User update create: boom', True),
], ids=['96', 'second-97', 'failed-delivery', 'not-json', 'failed'])
def test_a_create_the_guard_never_launched_leaves_nothing_to_restore(tmp_path, answers, upload_error, error,
                                                                      launched):
    shell = WriterShell(answers, upload_error)
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises(Failure, match=error) as raised:
        s.create()
    assert isinstance(raised.value, NotLaunched) is not launched
    # Drained either way, and the unit stays listed so its request file is removed.
    assert shell.events[-1] == 'drain' and not s.pending and len(s.units) == 1
    assert s.mutated is launched
    if not launched:
        # restore() would otherwise look for the sentinel only a launched create writes.
        assert s.restore() is None


def test_a_failed_drain_is_chained_to_the_writer_error(tmp_path):
    shell = WriterShell([(0, b'not a reply\n')], drain=b'{"status":"failed","error":"cgroup still populated"}')
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises(Failure, match='not a JSON object') as raised:
        s._probe('seed')
    assert 'Cannot confirm the user-update writer has stopped' in str(raised.value.__cause__)
    # Unconfirmed: the unit stays pending for the case drain.
    assert list(s.pending) == s.units and shell.events == [('launch', True), 'drain']


def test_a_failed_create_writer_is_drained_and_keeps_its_ownership(tmp_path):
    # The parser raises inside the writer's try, so the drain runs before the failure propagates.
    shell = WriterShell([(1, BOOM)])
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises(Failure) as raised:
        s._probe('create')
    assert type(raised.value) is Failure and str(raised.value) == 'User update create: boom'
    assert raised.value.__cause__ is None and raised.value.reply['error'] == 'boom'
    assert shell.events == [('launch', True), 'drain'] and not s.pending
    # The scenario ran and failed: the clone may exist, so the case still restores it.
    assert s.mutated is True and len(s.units) == 1


def test_a_failed_writer_whose_drain_fails_keeps_its_own_error_chained_to_the_drain(tmp_path):
    shell = WriterShell([(1, BOOM)], drain=b'{"status":"failed","error":"cgroup still populated"}')
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises(Failure) as raised:
        s._probe('create')
    assert type(raised.value) is Failure and str(raised.value) == 'User update create: boom'
    assert str(raised.value.__cause__).startswith('Cannot confirm the user-update writer has stopped')
    assert list(s.pending) == s.units and s.mutated is True


@pytest.mark.parametrize('answer', [
    (0, b'{"status":"passed","value":{"seen":true}}\n'),
    (0, BOOM),
    (1, PASSED),
], ids=['the reply before the envelope', 'failed with exit 0', 'passed with exit 1'])
def test_a_writer_reply_that_breaks_the_envelope_is_drained_too(tmp_path, answer):
    shell = WriterShell([answer])
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises(Failure, match='^user-update-create: ') as raised:
        s._probe('create')
    assert type(raised.value) is Failure
    assert shell.events == [('launch', True), 'drain'] and not s.pending and s.mutated is True


@pytest.mark.parametrize(('argv', 'stdin', 'error'), [
    (['user_update.py', 'preflight'], '', 'The request is not one JSON object'),
    (['user_update.py', 'preflight'], '[]', 'The request is not one JSON object'),
    (['user_update.py', 'preflight'], '{"token": ', 'The request is not one JSON object'),
    (['user_update.py', 'bogus'], '{}', 'Unexpected user update arguments'),
    (['user_update.py'], '{}', 'Unexpected user update arguments'),
    (['user_update.py', 'create', 'unit.json', 'extra'], '{}', 'Unexpected user update arguments'),
    (['user_update.py', 'create', 'missing.json'], '{}', 'The request file cannot be read'),
    (['user_update.py', 'create', 'list.json'], '{}', 'The request is not one JSON object'),
], ids=['empty stdin', 'a JSON list', 'broken JSON', 'unknown action', 'no action', 'extra word',
        'missing request file', 'a list in the request file'])
def test_a_wrong_user_update_start_is_refused_before_the_request_is_used(agent, monkeypatch, tmp_path, argv, stdin,
                                                                         error):
    (tmp_path / 'list.json').write_text('[1]')
    argv = [str(tmp_path / word) if word.endswith('.json') else word for word in argv]
    used = Mock(side_effect=AssertionError('the request was used'))
    monkeypatch.setattr(agent.profile, 'clone_name', used)
    code, reply = agent.main(argv, io.StringIO(stdin))
    assert (code, reply) == (2, {'status': 'failed', 'value': None, 'error': error, 'diagnostics': {}, 'steps': [],
                                 'error_code': 'refused'})
    used.assert_not_called()


@pytest.mark.parametrize(('answers', 'upload_error', 'events'), [
    ([ConnectionLost('lost SSH while the unit runs')], None, [('launch', True)]),
    ([CommandTimeout('user-update-create: no result within 1650 seconds')], None, [('launch', True)]),
    ([(97, b'')], ConnectionLost('lost SSH during the delivery'), [('launch', True), 'upload']),
], ids=['launch', 'timeout', 'delivery'])
def test_lost_transport_leaves_the_writer_for_the_case_drain(tmp_path, answers, upload_error, events):
    shell = WriterShell(answers, upload_error)
    s = shell.owner = UserUpdateScenario(runner_context(tmp_path, shell), '1190', '1200')
    s.last = {'boot_id': BOOT}
    with pytest.raises((ConnectionLost, CommandTimeout)):
        s.create()
    # No SSH drain: the case drain (over the CPU console when managed) owns the unit now.
    assert shell.events == events
    assert s.pending == {s.units[0]: BOOT} and s.mutated is True


def test_cleanup_removes_the_delivered_files_and_every_request_file(tmp_path, monkeypatch):
    def handler(argv, label, input):
        if label == 'user-update-drain-writer':
            return drain_reply(argv, label, input)
        assert label == 'user-update-remove-probes'
        return 0, b''
    shell = ScenarioShell(reply=lambda launch, input, label: (0, PASSED), handler=handler)
    context = runner_context(tmp_path, shell, deadline=time.time() + 4000)
    monkeypatch.setattr(UserUpdateScenario, 'begin', lambda self: setattr(self, 'last', {'boot_id': BOOT}))
    monkeypatch.setattr(UserUpdateScenario, 'restore', lambda self: None)
    from fone_testing.domains.profiles import user_update
    with user_update.user_update_scenario(context, '1190', '1200') as s:
        s._probe('seed')
        s._probe('observe')
        s._probe('prepare_boot')
    written = [split_guarded(call.argv).request_path for call in shell.runs()
               if split_guarded(call.argv) and split_guarded(call.argv).request_path]
    assert len(s.units) == 2 and sorted(set(written)) == sorted(SCENARIOS_DIR + '/' + u + '.json' for u in s.units)
    removal = shell.runs()[-1]
    assert (removal.argv, removal.label, removal.timeout) == (
        ['sudo', '-n', 'rm', '-f', '--', *(SCENARIOS_DIR + '/' + name for name in DELIVERED),
         *(SCENARIOS_DIR + '/' + unit + '.json' for unit in s.units)], 'user-update-remove-probes', 15)
    assert [call for call in shell.runs() if call.label == 'user-update-remove-probes'] == [removal]


def test_a_short_lease_password_inside_the_original_reply_does_not_refuse_a_writer(tmp_path):
    # The preflight reply is DUT text: a connection file named after the lab contains a short
    # password by chance. Only a password of eight characters or more is matched inside text.
    shell = ScenarioShell(reply=lambda launch, input, label: (0, PASSED), handler=drain_reply)
    context = runner_context(tmp_path, shell)
    context.network, context.secrets = {'username': 'flipper', 'address': '192.0.2.10'}, ['flip']
    s = UserUpdateScenario(context, '1190', '1200')
    s.last = {'boot_id': BOOT}
    s.request['original'] = {'update_guard': {'flipper-lab.nmconnection': 'digest'}}
    assert s._probe('create') == {'seen': True}
    launch = [call for call in shell.runs() if call.label == 'user-update-create'][-1]
    assert split_guarded(launch.argv).request_path == SCENARIOS_DIR + '/' + s.units[0] + '.json'
    assert launch.input == json.dumps(s.request).encode()
    assert s.mutated is True and not s.pending


def test_a_refused_writer_request_records_nothing_and_quarantines_nothing(tmp_path, monkeypatch):
    def removal(argv, label, input):
        assert label == 'user-update-remove-probes'
        return 0, b''
    shell = ScenarioShell(handler=removal)
    context = runner_context(tmp_path, shell, deadline=time.time() + 4000)
    context.secrets = ['lab-password-7f3a']
    monkeypatch.setattr(UserUpdateScenario, 'begin', lambda self: setattr(self, 'last', {'boot_id': BOOT}))
    from fone_testing.domains.profiles import user_update
    with pytest.raises(ValueError, match='never written to a request file'):
        with user_update.user_update_scenario(context, '1190', '1200') as s:
            s.request['original'] = {'runtime': {'failed_units': 'x lab-password-7f3a y'}}
            try:
                s._probe('create')
            finally:
                # Refused before ownership is recorded, and before any DUT call.
                assert (s.mutated, s.pending, s.units, shell.calls) == (False, {}, [], [])
    # restore() had nothing to restore: no quarantine, and the finalizer only removed the files.
    assert getattr(context, 'quarantined', None) is None
    assert [call.label for call in shell.calls] == ['user-update-remove-probes']
