"""User-facing Linux update, package rejection and persistence across real boots."""
from fone_testing.sdk import Dut, Profile
import allure
import pytest

from tests.linux.profiles.assertions import active, restored

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.user_update]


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


def verify_package_rejection(rejected):
    command = rejected['command']
    assert rejected['corrupt_sha256'] != rejected['package']['sha256']
    assert command['returncode'] == 1, command
    log = command['stdout'] + command['stderr']
    assert rejected['package_served'], log
    assert f"Checksum mismatch on {rejected['package']['path']};" in log, log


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
    @pytest.mark.fone_identity('8bd97d0d54d50a1f45d411cec321ae22', testops_id=16965,
        legacy_full_name='tests.product.profiles.test_[redacted]_update.TestUserUpdate#test_release_update_boot_and_persistence')
    def test_release_update_boot_and_persistence(self, dut: Dut, user_update_session, update_builds, reporting, verify_selected_candidate):
        verify_selected_candidate()
        source, target = update_builds
        with user_update_session(source, target) as scenario:
            created = scenario.create()
            started = scenario.boot(created['name'], created['subvolume'])
            active(started, scenario.original, created, reporting=reporting)
            baseline = scenario.snapshot()['observation']
            updated = scenario.update()
            with reporting.step('Verify the updater installed the selected newer stock and replaced the root'):
                assert updated['command']['returncode'] == 0, updated['command']
                assert updated['target']['build'] == target
                assert updated['target']['subvolume']['UUID'] != created['subvolume']['UUID']
                stock = '@stock-snapshots/' + Profile.DESKTOP.stock_name(target)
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
    @pytest.mark.fone_identity('61a8b32596523c57af62437f586a3249', testops_id=16966,
        legacy_full_name='tests.product.profiles.test_[redacted]_update.TestUserUpdate#test_invalid_package_rejection_and_recovery')
    def test_invalid_package_rejection_and_recovery(self, dut: Dut, user_update_session, update_builds, reporting, verify_selected_candidate):
        verify_selected_candidate()
        source, target = update_builds
        with user_update_session(source, target) as scenario:
            created = scenario.create()
            started = scenario.boot(created['name'], created['subvolume'])
            active(started, scenario.original, created, reporting=reporting)
            baseline = scenario.snapshot()['observation']
            rejected = scenario.reject_invalid_package()
            with reporting.step('Verify package corruption was detected and no target stock or root was committed'):
                verify_package_rejection(rejected)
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
