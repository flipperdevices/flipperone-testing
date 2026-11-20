"""Real profile tools and artifacts, on a test-owned filesystem on the DUT."""
import allure
import pytest

from fone_testing.domains.profiles.operations import Profiles


pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.fone_metadata(
    test_type='Functional',
    component='Profiles', suite='Lifecycle', level='Integration', intent='Business',
    primary_system='CPU Linux', systems=('CPU Linux',), interfaces=('CLI', 'Btrfs'),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='High')]


@allure.epic('Boot & Profiles')
@allure.feature('Profile creation and restoration')
@allure.title('Create, snapshot, rename, restore and delete a genuine product profile')
def test_profile_create_snapshot_restore_delete(suite, dut, reporting):
    result = Profiles(suite).observe('profile-lifecycle')
    with reporting.step('Verify profile identities, immutable restore point, data restoration and complete deletion'):
        assert result['created']['UUID'] == result['renamed']['UUID'], result
        assert 'readonly' in result['saved']['Flags'], result
        assert result['saved']['Parent UUID'] == result['created']['UUID'], result
        assert result['restored']['Parent UUID'] == result['saved']['UUID'], result
        assert result['restored']['UUID'] != result['created']['UUID'], result
        assert result['restored_contents'] == 'before snapshot\n', result
        assert result['boot_entries'] and result['renamed_entries'], result
        assert not result['leftovers'], result


@allure.epic('Boot & Profiles')
@allure.feature('Linux profile update and rollback')
@allure.title('Update a real Linux profile to a newer build, preserve configuration and roll back')
def test_linux_profile_update_and_rollback(suite, dut, reporting):
    result = Profiles(suite).observe('linux-update')
    with reporting.step('Verify the new build, configuration migration, forced system replacement and rollback'):
        assert result['updated_origin'] == result['expected_origin'], result
        assert result['updated_origin'] != result['old_origin'], result
        assert result['updated_build'] == result['expected_build'], result
        assert result['after']['Parent UUID'] == result['target_stock']['UUID'], result
        assert result['after']['UUID'] != result['before']['UUID'], result
        assert result['config'] == 'preserve configuration\n', result
        assert result['system_change_dropped'], result
        assert result['rollback_origin'] == result['old_origin'], result
        assert result['rollback_build'] == result['old_build'], result
        assert result['rollback']['UUID'] == result['before']['UUID'], result
        assert result['rollback_config'] == 'preserve configuration\n', result
        assert result['rollback_system'] == 'discard forced system changes\n', result
        assert result['boot_entries'] and result['rollback_entries'], result
