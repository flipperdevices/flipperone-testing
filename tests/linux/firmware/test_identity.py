"""Linux smoke against the runtime prepared by fo-lab; no firmware selection."""
import allure
import pytest

from tests.linux.firmware.assertions import assert_linux_identity

pytestmark = [pytest.mark.fone_platform('linux'), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Linux runtime identity')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Firmware',
    suite='Identity',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
@allure.title('Verify the prepared Linux runtime identity')
@pytest.mark.fone_identity('cab54c6d372ee9c446d7e9297cd5b08c', testops_id=14932,
    legacy_full_name='tests.product.firmware.test_identity#test_prepared_linux_identity')
def test_prepared_linux_identity(linux_identity, expected_linux_identity, reporting):
    assert_linux_identity(linux_identity, expected_linux_identity, reporting)
