"""Real updater request/origin/payload contracts with filesystem I/O in a fake DUT."""
from contextlib import contextmanager
import io
import json
import shutil
from types import SimpleNamespace

import pytest

from fone_testing.domains.profiles.operations import Profiles
from fone_testing.platforms.linux.scenarios import Scenarios
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.scenario_loader import load

agent = load('linux_update')
_profile_volume = load('_profile_volume')


@pytest.fixture
def update_dut(monkeypatch, tmp_path):
    top = tmp_path / 'volume'
    top.mkdir()
    (top / '@stock-snapshots').mkdir()
    entries = top / 'boot/loader/entries'
    entries.mkdir(parents=True)
    identities, calls = {}, []
    fixture = SimpleNamespace(top=top, calls=calls, corrupt=None, published='')

    def stock(build):
        path = top / '@stock-snapshots' / ('@Desktop_' + build + '_stock')
        if not path.exists():
            (path / 'etc').mkdir(parents=True)
            (path / 'usr/lib/modules/test').mkdir(parents=True)
            (path / 'etc/profile_origin').write_text('origin_stock_name=@Desktop_' + build + '_stock\n')
            (path / 'usr/lib/os-release').write_text('BUILD_ID="' + build + '"\n')
            (path / 'etc/os-release').symlink_to('/usr/lib/os-release')
            (path / 'usr/lib/modules/test/vmlinuz').write_bytes(b'kernel artifact fixture')
            (path / 'usr/lib/modules/test/initrd').write_bytes(b'initrd artifact fixture')
            identities[path.name] = {'UUID': 'stock-' + build, 'Flags': 'readonly'}
        return path

    def copy(source, destination):
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(source, destination, symlinks=True)
        identities[destination.name] = {'UUID': 'profile-' + str(len(calls)),
                                         'Parent UUID': identities[source.name]['UUID'], 'Flags': '-'}
        (entries / (destination.name + '.conf')).write_text(
            'options rootflags=subvol=' + destination.name + '\n'
            'linux /' + destination.name + '/usr/lib/modules/test/vmlinuz\n'
            'initrd /' + destination.name + '/usr/lib/modules/test/initrd\n')

    def run(*argv, **kwargs):
        calls.append((argv, kwargs))
        assert argv[1:3] == ('-d', '/dev/loop99'), 'Every write must name the owned disposable device'
        if argv[0] == 'create-profile':
            assert argv[3] == '-y'
            copy(top / argv[-2], top / argv[-1])
        elif argv[0] == 'delete-profile':
            assert argv[3] == '-y'
            shutil.rmtree(top / argv[-1])
            (entries / (argv[-1] + '.conf')).unlink()
        elif argv[0] == 'update-profile' and argv[3] == '--force':
            build, name = argv[-2:]
            assert kwargs['timeout'] == 600
            assert kwargs['env']['FLIPPER_UPDATE_CACHE'] == str(tmp_path / 'cache')
            current = top / name
            marker = current / 'etc/qa-update-sentinel'
            config = marker.read_bytes() if marker.exists() else None
            saved = top / (name + '-kept')
            if (current / 'usr/lib/qa-update-sentinel').exists():
                shutil.copytree(current, saved, symlinks=True)
                identities[saved.name] = dict(identities[name])
            copy(stock(build), current)
            if config is not None:
                (current / 'etc/qa-update-sentinel').write_bytes(config)
            if build == '1199':
                # The real bootstrap updater may prune the initial candidate
                # stock; the measured upgrade must ask the updater for it again.
                shutil.rmtree(top / '@stock-snapshots/@Desktop_1200_stock')
                if fixture.corrupt == 'origin':
                    (current / 'etc/profile_origin').write_text('origin_stock_name=@Desktop_1198_stock\n')
                elif fixture.corrupt == 'version':
                    (current / 'usr/lib/os-release').write_text('BUILD_ID="1198"\n')
                elif fixture.corrupt == 'stock-version':
                    (stock(build) / 'usr/lib/os-release').write_text('BUILD_ID="1198"\n')
                elif fixture.corrupt == 'writable-stock':
                    identities[stock(build).name]['Flags'] = '-'
        elif argv[0] == 'update-profile' and argv[3:5] == ('--list', '--all'):
            assert (top / argv[-1]).is_dir(), 'The updater lists builds for an existing profile'
            return fixture.published
        elif argv[0] == 'update-profile' and argv[3] == '--rollback':
            name = argv[-1]
            saved = top / (name + '-kept')
            before = dict(identities[saved.name])
            copy(saved, top / name)
            identities[name] = before
        else:
            pytest.fail('Unexpected product tool request: ' + repr(argv))
        return ''

    @contextmanager
    def volume(**kwargs):
        assert kwargs == {'image_gib': 16, 'free_gib': 20}
        yield top, '/dev/loop99', '@Desktop_1200_stock', tmp_path

    stock('1200')
    monkeypatch.setattr(_profile_volume, 'volume', volume)
    monkeypatch.setattr(_profile_volume, 'run', run)
    monkeypatch.setattr(_profile_volume, 'info', lambda path: dict(identities[path.name]))
    monkeypatch.setattr(agent.shutil, 'which', lambda tool: '/usr/bin/' + tool)
    return fixture


def test_latest_candidate_update_bootstraps_real_older_stock_then_upgrades_and_rolls_back(update_dut):
    result = agent.linux_update('1200', '1199')
    tools = [argv[0] for argv, kwargs in update_dut.calls]
    assert tools == ['create-profile', 'update-profile', 'delete-profile',
                     'create-profile', 'update-profile', 'update-profile']
    forces = [argv[-2] for argv, kwargs in update_dut.calls
              if argv[0] == 'update-profile' and argv[3] == '--force']
    assert forces == ['1199', '1200']
    assert result['installed_origin'] == '@Desktop_1200_stock'
    assert result['bootstrap']['observed_build'] == result['bootstrap']['stock_build'] == '1199'
    assert result['old_origin'] == result['rollback_origin'] == '@Desktop_1199_stock'
    assert result['updated_origin'] == result['expected_origin'] == '@Desktop_1200_stock'
    assert result['updated_build'] == '1200' and result['rollback_build'] == '1199'
    assert result['before']['Parent UUID'] == 'stock-1199'
    assert result['rollback']['UUID'] == result['before']['UUID']
    assert result['config'] == result['rollback_config'] == 'preserve configuration\n'
    assert result['system_change_dropped']
    assert result['rollback_system'] == 'discard forced system changes\n'


@pytest.mark.parametrize('corruption', ['origin', 'version', 'stock-version', 'writable-stock'])
def test_bootstrap_identity_and_readonly_contract_fail_before_measured_upgrade(update_dut, corruption):
    update_dut.corrupt = corruption
    with pytest.raises(RuntimeError, match='requested older source build'):
        agent.linux_update('1200', '1199')
    assert [argv[0] for argv, kwargs in update_dut.calls] == ['create-profile', 'update-profile']


PUBLISHED = """profile @QA-fixture Desktop 1200
kept @QA-fixture_1100
build 1201 dev 398000000
build 1200 dev 0
build 1199 dev 351000000
build 1198 dev 352000000
"""


def test_a_just_installed_candidate_updates_from_the_newest_older_published_build(update_dut):
    update_dut.published = PUBLISHED
    result = agent.linux_update('1200')
    forces = [argv[-2] for argv, kwargs in update_dut.calls
              if argv[0] == 'update-profile' and argv[3] == '--force']
    assert forces == ['1199', '1200']
    assert result['bootstrap']['build'] == '1199'
    assert result['bootstrap']['chosen'] == 'newest older build of the same channel'
    assert result['old_build'] == result['rollback_build'] == '1199' and result['updated_build'] == '1200'


def test_a_requested_source_build_is_used_without_asking_the_updater_for_a_list(update_dut):
    result = agent.linux_update('1200', '1199')
    assert result['bootstrap']['chosen'] == 'requested'
    assert not [argv for argv, kwargs in update_dut.calls if '--list' in argv]


@pytest.mark.parametrize('listing,chosen', [
    ('build 1354 dev 0\nbuild 1353 refs/pull/209/head 9\nbuild 1352 dev 9\nbuild 1337 dev 9\n', '1352'),
    ('build 1355 dev 9\nbuild 1354 nightly 0\nbuild 1352 dev 9\nbuild 1340 nightly 9\n', '1340'),
])
def test_the_older_build_comes_from_the_channel_of_the_target(monkeypatch, listing, chosen):
    monkeypatch.setattr(_profile_volume, 'run', lambda *argv, **kwargs: listing)
    assert agent.older_published_build('/dev/loop99', '@QA', '1354', {}) == chosen


@pytest.mark.parametrize('listing,reason', [
    ('profile @QA Desktop 1200\nbuild 1201 dev 9\nbuild 1200 dev 0\n', 'no build older than 1200 on channel dev'),
    ('profile @QA Desktop 1200\nbuild 1200 dev 0\nbuild 1199 refs/pull/7/head 9\n', 'no build older than 1200'),
    ('profile @QA Desktop 1200\nbuild 1199 dev 9\n', 'does not list target build 1200'),
    ('', 'does not list target build 1200'),
])
def test_without_a_published_older_build_the_update_fails_and_names_the_override(update_dut, listing, reason):
    update_dut.published = listing
    with pytest.raises(RuntimeError, match=reason) as failure:
        agent.linux_update('1200')
    assert 'FO_TEST_LINUX_UPDATE_SOURCE_BUILD' in str(failure.value)
    assert [argv[0] for argv, kwargs in update_dut.calls] == ['create-profile', 'update-profile']


def test_standalone_newer_target_still_upgrades_directly_without_bootstrap(update_dut):
    result = agent.linux_update('1300')
    assert result['bootstrap'] is None
    assert result['old_origin'] == result['rollback_origin'] == '@Desktop_1200_stock'
    assert result['updated_build'] == '1300' and result['rollback_build'] == '1200'
    assert [argv[0] for argv, kwargs in update_dut.calls] == [
        'create-profile', 'update-profile', 'update-profile']


@pytest.mark.parametrize('source', ['latest', '', ' 1199', '1199;true', 1199, '1200', '1201'])
def test_source_build_is_strict_numeric_and_older_before_allocating_volume(monkeypatch, source):
    monkeypatch.setattr(_profile_volume, 'volume', lambda: pytest.fail('Invalid source must not allocate storage'))
    with pytest.raises(RuntimeError, match='FO_TEST_LINUX_UPDATE_SOURCE_BUILD'):
        agent.linux_update('1200', source)


def test_request_protocol_forwards_the_optional_real_source_build(monkeypatch, capsys):
    request = {'build': '1200', 'source_build': '1199'}
    monkeypatch.setattr(agent.sys, 'stdin', io.StringIO(json.dumps(request)))
    calls = []
    def update(build, source_build):
        calls.append((build, source_build))
        return {'updated_build': build, 'old_build': source_build}
    monkeypatch.setattr(agent, 'linux_update', update)
    assert _profile_volume.serve(['run'], agent.scenario, ('build', 'source_build')) == 0
    assert calls == [('1200', '1199')]
    reply = json.loads(capsys.readouterr().out)
    assert reply['status'] == 'passed' and reply['value'] == {'updated_build': '1200', 'old_build': '1199'}


# A passed reply envelope with the value given as JSON bytes.
ENVELOPE = b'{"status":"passed","value":%s,"error":null,"diagnostics":{},"steps":[]}'


@pytest.mark.parametrize('candidate,target', [({'linux': {'expect': {'BUILD_ID': '1200'}}}, '1200'),
                                             ({'mcu': {'expect': {}}}, '1300'), (None, '1300')])
def test_profile_adapter_selects_candidate_only_for_real_linux_candidate(monkeypatch, candidate, target):
    monkeypatch.setenv('FO_TEST_LINUX_UPDATE_BUILD', '1300')
    monkeypatch.setenv('FO_TEST_LINUX_UPDATE_SOURCE_BUILD', '1199')
    calls, admissions = [], []
    def run(argv, label, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=ENVELOPE % b'{"updated":true}')
    context = SimpleNamespace(candidate=candidate, expected={'BUILD_ID': '1200'}, reporting=None,
                              remote='/var/tmp/qa', remaining=lambda cap: admissions.append(cap) or cap,
                              shell=SimpleNamespace(upload=lambda *args: None, run=run))
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    assert Profiles(context).observe('linux-update') == {'updated': True}
    argv, arguments = calls[0]
    assert json.loads(arguments['input']) == {'build': target, 'source_build': '1199'}
    assert argv[argv.index('--kill-after=75') + 1:] == ['1700', 'python3', '-B', '/var/tmp/qa/scenarios/linux_update.py',
                                                      'run']
    assert arguments['timeout'] == 1800 and admissions == [1900]


def test_profile_lifecycle_keeps_its_original_execution_budget(monkeypatch):
    calls, admissions = [], []
    def run(argv, label, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=ENVELOPE % b'{}')
    context = SimpleNamespace(reporting=None, remote='/var/tmp/qa',
                              remaining=lambda cap: admissions.append(cap) or cap,
                              shell=SimpleNamespace(upload=lambda *args: None, run=run))
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    Profiles(context).observe('profile-lifecycle')
    assert json.loads(calls[0][1]['input']) == {}
    assert calls[0][0][calls[0][0].index('--kill-after=75') + 1:] == [
        '900', 'python3', '-B', '/var/tmp/qa/scenarios/profile_tools_lifecycle.py', 'run']
    assert calls[0][1]['timeout'] == 1000 and admissions == [1100]


def test_a_scenario_the_outer_timeout_ended_fails_with_exactly_failure():
    # GNU timeout exits 124 after the scenario handled its SIGTERM and printed a failed envelope.
    interrupted = (b'{"status":"failed","value":null,"error":"Profile scenario interrupted; restoring owned mounts'
                   b' and loop device","error_code":"interrupted","diagnostics":{},"steps":[]}')
    context = SimpleNamespace(reporting=None, remote='/var/tmp/qa', remaining=lambda cap: cap,
                              shell=SimpleNamespace(upload=lambda *args: None,
                                                    run=lambda argv, label, **kwargs: SimpleNamespace(
                                                        returncode=124, stdout=interrupted)))
    context.dut = SimpleNamespace(scenarios=Scenarios(context))
    with pytest.raises(Failure) as failure:
        Profiles(context).observe('profile-lifecycle')
    assert type(failure.value) is Failure
    assert str(failure.value) == ('Profile scenario failed: timed out after 900 s on the DUT: '
                                  'Profile scenario interrupted; restoring owned mounts and loop device')
    assert failure.value.reply['error_code'] == 'interrupted'


def test_linux_update_budget_failure_is_valid_for_nightly_and_standalone(monkeypatch):
    context = SimpleNamespace(candidate={'linux': {}}, expected={'BUILD_ID': '1200'},
                              reporting=None, remaining=lambda cap: cap - 1)
    with pytest.raises(Failure, match='1900 seconds remaining; increase the test execution budget'):
        Profiles(context).observe('linux-update')


def test_candidate_without_build_identity_never_falls_back_to_unrelated_environment_target(monkeypatch):
    monkeypatch.setenv('FO_TEST_LINUX_UPDATE_BUILD', '9999')
    context = SimpleNamespace(candidate={'linux': {}}, expected=None, reporting=None)
    with pytest.raises(Failure, match='Selected Linux candidate has no expected BUILD_ID'):
        Profiles(context).observe('linux-update')
