"""Initial read-only functional coverage of installed product profiles."""
import allure
import pytest
from fone_testing.platforms.linux.profiles import entry_profile

pytestmark = pytest.mark.fone_platform('linux')


@allure.epic('Boot & Profiles')
@allure.feature('Product profile selection')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Profiles', suite='Boot catalog', level='Integration',
    intent='Business', primary_system='CPU Linux', systems=('CPU Linux', 'Storage'),
    interfaces=('CLI',), release_lanes=('RC', 'Regression', 'Nightly'), criticality='Core',
)
class TestProductProfiles:
    @allure.title('Running profile agrees with the mounted root and profile catalog')
    @pytest.mark.fone_requires_option('--expected-product-profile')
    @pytest.mark.fone_identity('884ed1e0b6efe315377acb7a4a9e4f97', testops_id=16714,
        legacy_full_name='tests.product.profiles.test_catalog.TestProductProfiles#test_booted_profile_matches_root')
    def test_booted_profile_matches_root(self, product_profile_snapshot, expected_product_profile, reporting, verify_selected_candidate):
        verify_selected_candidate()
        expected = expected_product_profile
        value = product_profile_snapshot
        with reporting.step('Compare the expected product profile with the booted Btrfs root'):
            assert value['root']['fstype'] == 'btrfs', 'Product profiles require Btrfs'
            assert value['root']['fsroot'] == '/@' + expected, 'A different product root is mounted'
            booted = [p for p in value['profiles'] if p['booted']]
            assert len(booted) == 1, value['profiles']
            assert booted[0]['name'] == '@' + expected, 'Profile catalog disagrees with the mounted root'

    @allure.title('Every installed product profile has a complete kernel/initrd boot entry')
    @pytest.mark.fone_identity('7e5b9a081f5905dd9f2abc72223bf9cb', testops_id=16712,
        legacy_full_name='tests.product.profiles.test_catalog.TestProductProfiles#test_installed_profiles_have_boot_artifacts')
    def test_installed_profiles_have_boot_artifacts(self, product_profile_snapshot, reporting, verify_selected_candidate):
        verify_selected_candidate()
        value = product_profile_snapshot
        with reporting.step('Verify each installed profile has its own kernel, initrd and boot options'):
            assert value['profiles'], 'No installed product profiles were reported'
            for profile in value['profiles']:
                entries = [entry for entry in value['entries'] if entry_profile(entry) == profile['name']]
                assert entries, f'No boot entry for {profile["name"]}'
                # Old unusable entries must not hide the absence of one complete entry.
                usable = [entry for entry in entries if entry['fields'].get('version')
                          and {f['kind'] for f in entry['files']} == {'linux', 'initrd'}
                          and all(f['present'] for f in entry['files'])]
                assert usable, f'No complete kernel/initrd pair for {profile["name"]}'
