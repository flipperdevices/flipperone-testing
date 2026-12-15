"""Product expectations for actual profile roots, persistent changes and rollback."""
import re
from fone_testing.runtime.steps import step


@step('Verify a real writable clone of the shipped Flipper golden base')
def created(original, value, reporting=None):
    assert value['name'] == original['name_new']
    assert value['subvolume']['Parent UUID'] == original['stock_subvolume']['UUID']
    assert value['subvolume']['UUID'] not in (original['stock_subvolume']['UUID'], original['subvolume']['UUID'])
    assert value['release'] == original['stock_release']
    assert value['machine_id'] == 'uninitialized'


@step('Verify the mounted root identity, product build, hostname and working services')
def active(value, original, expected, *, origin=False, reporting=None):
    assert value['fstype'] == 'btrfs' and value['uuid'] == original['filesystem_uuid']
    assert value['fsroot'] == '/' + expected['name']
    assert value['profile']['subvolume'] == expected['subvolume']
    expected_release = original['runtime']['profile']['release'] if origin else original['stock_release']
    assert value['profile']['release']['BUILD_ID'] == expected_release['BUILD_ID']
    if origin:
        assert value['kernel'] == original['runtime']['kernel']
    else:
        assert value['kernel'] in original['stock_kernels'], 'Running kernel is outside the selected golden base'
    assert value['hostname'] == value['running_hostname'] == value['profile']['hostname']
    assert value['ssh_active'] == 'active' and re.fullmatch('[a-f0-9]{32}', value['ssh_invocation'])
    assert value['default_target_active'] == 'active'
    if not origin:
        assert value['default_target'] == original['stock_default_target']
    baseline_failures = {line.split()[0] for line in original['runtime']['failed_units'].splitlines() if line.strip()}
    failures = {line.split()[0] for line in value['failed_units'].splitlines() if line.strip()}
    assert failures <= baseline_failures, 'Profile boot introduced failed systemd units: ' + str(failures - baseline_failures)
    assert value['system_running'] in ('running', 'degraded'), 'Systemd startup state: ' + value['system_running']
    assert re.fullmatch('[a-f0-9]{32}', value['profile']['machine_id'])


@step('Verify changed, deleted and newly created data after a real profile handover')
def changed(value, token, reporting=None):
    assert value['profile']['state'] == {'changed.conf': 'after-' + token + '\n',
        'removed.conf': None, 'added.conf': 'added-' + token + '\n'}
    assert value['hostname'].endswith('-' + token[:8])


@step('Verify snapshot ancestry, reverted configuration and removal of post-snapshot data')
def rolled_back(value, original, previous, restore_point, token, reporting=None):
    assert restore_point['snapshot_readonly'] is True
    assert value['profile']['subvolume']['UUID'] != previous['subvolume']['UUID']
    assert value['profile']['subvolume']['Parent UUID'] == restore_point['snapshot_subvolume']['UUID']
    assert value['profile']['state'] == {'changed.conf': 'before-' + token + '\n',
        'removed.conf': 'keep-' + token + '\n', 'added.conf': None}
    assert value['hostname'] == restore_point['runtime']['hostname']
    assert value['profile']['release'] == original['stock_release']


@step('Verify return to the original profile, protected configuration and complete cleanup')
def restored(value, original, reporting=None):
    active(value['runtime'], original, {'name': original['name'], 'subvolume': original['subvolume']},
           origin=True, reporting=reporting)
    assert value['runtime']['hostname'] == original['runtime']['hostname']
    assert value['guard'] == original['guard']
    assert value['catalog'] == original['catalog']
    assert value['entries'] == original['entries']
    assert value['runtime']['origin_sentinel'] is None
