"""Initial read-only functional coverage of installed product profiles."""
import allure
import pytest
from fone_testing.domains.profiles.operations import entry_profile

pytestmark = pytest.mark.fone_platform('linux')


@pytest.fixture
def product_profile_snapshot(dut):
    return dut.profiles.snapshot()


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
    def test_booted_profile_matches_root(self, product_profile_snapshot, pytestconfig, suite, reporting):
        expected = (suite.expected.get('profile') if getattr(suite, 'profile', None)
                    else pytestconfig.getoption('--expected-product-profile'))
        if not expected:
            pytest.fail('Profile behavior requires an explicit --expected-product-profile')
        value = product_profile_snapshot
        with reporting.step('Compare the expected product profile with the booted Btrfs root'):
            assert value['root']['fstype'] == 'btrfs', 'Product profiles require Btrfs'
            assert value['root']['fsroot'] == '/@' + expected, 'A different product root is mounted'
            booted = next(p for p in value['profiles'] if p['booted'])
            assert booted['name'] == '@' + expected, 'Profile catalog disagrees with the mounted root'

    @allure.title('Every installed product profile has a complete kernel/initrd boot entry')
    def test_installed_profiles_have_boot_artifacts(self, product_profile_snapshot, reporting):
        value = product_profile_snapshot
        with reporting.step('Verify each installed profile has its own kernel, initrd and boot options'):
            for profile in value['profiles']:
                entries = [entry for entry in value['entries'] if entry_profile(entry) == profile['name']]
                assert entries, f'No boot entry for {profile["name"]}'
                # Old unusable entries must not hide the absence of one complete entry.
                usable = [entry for entry in entries if entry['fields'].get('version')
                          and {f['kind'] for f in entry['files']} == {'linux', 'initrd'}
                          and all(f['present'] for f in entry['files'])]
                assert usable, f'No complete kernel/initrd pair for {profile["name"]}'
