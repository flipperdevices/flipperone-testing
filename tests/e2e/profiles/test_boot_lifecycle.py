"""Boot actual shipped Flipper profiles and verify persistence, rollback and return."""
from fone_testing.sdk import Dut, Profile
import allure
import pytest
from tests.linux.profiles.assertions import (
    created as verify_created, active as verify_active, changed as verify_changed,
    rolled_back as verify_rolled_back, restored as verify_restored,
)

pytestmark = pytest.mark.fone_platform('linux')


# Keep the original pytest parameter and TestOps history across profile renames.
@pytest.fixture(params=[role.value[-1] for role in (Profile.DESKTOP, Profile.BASE)])
def kind(request):
    return Profile.from_name(request.param)


@allure.epic('Boot & Profiles')
@allure.feature('Product profile management')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Profiles', suite='Profile lifecycle', level='Integration',
    intent='Business', primary_system='CPU Linux', systems=('CPU Linux', 'Storage', 'MCU'),
    interfaces=('CLI', 'UART'), release_lanes=('RC', 'Regression', 'Nightly'), criticality='Core',
)
class TestProfileLifecycle:
    @allure.title('Create, boot, modify and roll back the shipped {kind} profile, then restore the original')
    @pytest.mark.fone_identity('b4aa47782e0c35e4c70064f5feb95048', testops_id=16713,
        legacy_full_name='tests.product.profiles.test_boot_lifecycle.TestProfileLifecycle#test_create_change_rollback_return')
    def test_create_change_rollback_return(self, dut: Dut, profile_session, kind, reporting, verify_selected_candidate):
        verify_selected_candidate()
        with profile_session(kind) as scenario:
            original = scenario.original
            created = scenario.create()
            verify_created(original, created, reporting=reporting)
            initial = scenario.boot(created['name'], created['subvolume'])
            verify_active(initial, original, created, reporting=reporting)
            point = scenario.snapshot()
            scenario.change()
            returned = scenario.boot(original['name'], original['subvolume'])
            verify_active(returned, original, {'name': original['name'], 'subvolume': original['subvolume']},
                              origin=True, reporting=reporting)
            persistent = scenario.boot(created['name'], created['subvolume'])
            verify_active(persistent, original, created, reporting=reporting)
            verify_changed(persistent, scenario.request['token'], reporting=reporting)
            scenario.boot(original['name'], original['subvolume'])
            rolled = scenario.rollback()
            restored = scenario.boot(rolled['name'], rolled['subvolume'])
            verify_active(restored, original, rolled, reporting=reporting)
            verify_rolled_back(restored, original, created, point, scenario.request['token'], reporting=reporting)
        verify_restored(scenario.restored, original, reporting=reporting)
