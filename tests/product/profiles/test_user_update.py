"""User-facing Linux update, package rejection and persistence across real boots."""
import os

import allure
import pytest

from tests.product.profiles.assertions import active, restored

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.user_update]


@pytest.fixture
def update_builds(request, suite, reporting):
    if hasattr(suite, '_user_update_builds'):
        return suite._user_update_builds
    source = request.config.getoption('--user-update-source-build') or os.getenv('FO_TEST_LINUX_UPDATE_SOURCE_BUILD')
    target = request.config.getoption('--user-update-target-build') or os.getenv('FO_TEST_LINUX_UPDATE_BUILD')
    if getattr(suite, 'profile', None):
        selected = suite.expected['BUILD_ID']
        if target and target != selected:
            pytest.fail('User update must target the exact selected nightly/RC rootfs build')
        target = selected
        if not source:
            from fone_testing.domains.profiles.update_source import release_source
            with reporting.step('Pin the latest published release rootfs older than the selected candidate'):
                provenance = release_source(target)
                reporting.attach_json('User update source provenance', provenance)
                source = provenance['source']
    if not source or not target:
        pytest.fail('Select the release source with --user-update-source-build and the current '
                    'target with --user-update-target-build')
    if not all(value.isdecimal() and int(value) > 0 for value in (source, target)) or int(source) >= int(target):
        pytest.fail('User update requires numeric source < target rootfs builds')
    suite._user_update_builds = (source, target)
    return source, target


def verify_persistence(before, after, reporting):
    with reporting.step('Verify user configuration, saved network profiles and shared home data survived'):
        assert before['home_sha256'] is not None
        assert after['home_sha256'] == before['home_sha256']
        assert after['config'] == before['config']
        assert before['desktop_single_click'] == after['desktop_single_click'] == 'true'
        assert after['runtime']['hostname'] == before['runtime']['hostname']
        assert after['runtime']['profile']['machine_id'] == before['runtime']['profile']['machine_id']
        assert before['connections'], 'No saved connection was seeded for persistence verification'
        assert before['saved_connection_uuid']
        assert after['saved_connection_uuid'] == before['saved_connection_uuid']
        for name, digest in before['connections'].items():
            assert after['connections'].get(name) == digest
        assert after['active_wifi'] == before['active_wifi']


def verify_updated_boot(booted, original, updated, target, baseline, reporting):
    stock = updated['stock']
    assert stock['build'] == target
    expected = {**original, 'stock_release': {'BUILD_ID': target},
                'stock_kernels': stock['kernels'], 'stock_default_target': stock['default_target']}
    active(booted, expected, updated['target'], reporting=reporting)
    with reporting.step('Verify the updated root, new boot, target build, kernel and running services'):
        assert booted['profile']['release']['BUILD_ID'] == target
        assert booted['kernel'] in stock['kernels']
        assert booted['boot_id'] != baseline['runtime']['boot_id']
        assert booted['ssh_active'] == booted['default_target_active'] == 'active'


@allure.epic('Boot & Profiles')
@allure.feature('User update and recovery')
@allure.issue('https://github.com/flipperdevices/flipperone-system-testing/issues/34')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Profiles', suite='User update', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux', 'Storage'), interfaces=('CLI', 'Btrfs', 'SSH'),
    release_lanes=('RC', 'Regression', 'Nightly'), criticality='Core',
)
class TestUserUpdate:
    @allure.title('Update the release profile with the shipped updater, boot it and preserve user data')
    def test_release_update_boot_and_persistence(self, dut, update_builds, reporting):
        source, target = update_builds
        with dut.profiles.user_update(source, target) as scenario:
            created = scenario.create()
            started = scenario.boot(created['name'], created['subvolume'])
            active(started, scenario.original, created, reporting=reporting)
            baseline = scenario.snapshot()['observation']
            updated = scenario.update()
            with reporting.step('Verify the updater installed the selected newer stock and replaced the root'):
                assert updated['command']['returncode'] == 0, updated['command']
                assert updated['target']['build'] == target
                assert updated['target']['subvolume']['UUID'] != created['subvolume']['UUID']
                stock = '@stock-snapshots/@Desktop_' + target + '_stock'
                assert updated['target']['subvolume']['Parent UUID'] == updated['observation']['catalog'][stock]['uuid']
            booted = scenario.boot(updated['target']['name'], updated['target']['subvolume'], cold=True)
            verify_updated_boot(booted, scenario.original, updated, target, baseline, reporting)
            verify_persistence(baseline, scenario.observe(expected_wifi=baseline['active_wifi']), reporting)
        restored(scenario.restored, scenario.original, reporting=reporting)
        with reporting.step('Verify update fixtures and protected network configuration were cleaned up'):
            assert scenario.restored['home_fixture_removed']
            assert scenario.restored['desktop_restored']
            assert scenario.restored['update_guard'] == scenario.original['update_guard']

    @allure.title('Reject a corrupted real update package, reboot the unchanged profile and preserve data')
    def test_invalid_package_rejection_and_recovery(self, dut, update_builds, reporting):
        source, target = update_builds
        with dut.profiles.user_update(source, target) as scenario:
            created = scenario.create()
            started = scenario.boot(created['name'], created['subvolume'])
            active(started, scenario.original, created, reporting=reporting)
            baseline = scenario.snapshot()['observation']
            rejected = scenario.reject_invalid_package()
            with reporting.step('Verify package corruption was detected and no target stock or root was committed'):
                assert rejected['corrupt_sha256'] != rejected['package']['sha256']
                assert rejected['command']['returncode'] == 1, rejected['command']
                log = rejected['command']['stdout'] + rejected['command']['stderr']
                assert 'checksum' in log.lower(), log
                assert rejected['after']['catalog'] == rejected['before']['catalog']
                assert rejected['after']['entries'] == rejected['before']['entries']
                assert rejected['after']['runtime']['profile']['subvolume'] == created['subvolume']
                assert rejected['after']['runtime']['profile']['release']['BUILD_ID'] == source
            scenario.boot(created['name'], created['subvolume'], cold=True)
            recovered = scenario.observe(expected_wifi=baseline['active_wifi'])
            with reporting.step('Verify a new boot returned the exact original test root and working services'):
                assert recovered['runtime']['boot_id'] != baseline['runtime']['boot_id']
                assert recovered['runtime']['profile']['release']['BUILD_ID'] == source
            active(recovered['runtime'], scenario.original, created, reporting=reporting)
            verify_persistence(baseline, recovered, reporting)
        restored(scenario.restored, scenario.original, reporting=reporting)
        with reporting.step('Verify failure-case fixtures and protected network configuration were cleaned up'):
            assert scenario.restored['home_fixture_removed']
            assert scenario.restored['desktop_restored']
            assert scenario.restored['update_guard'] == scenario.original['update_guard']
