"""Linux smoke against the runtime prepared by fo-lab; no firmware selection."""
import allure
import pytest

from tests.product.firmware.assertions import assert_linux_identity

pytestmark = [pytest.mark.fo_platform('linux'), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Linux runtime identity')
@pytest.mark.fo_metadata(
    component='Firmware', suite='Identity', level='Integration',
    intent="Technical", primary_system='CPU Linux', systems=('CPU Linux',),
    interfaces=('CLI',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
)
@allure.title('Verify the prepared Linux runtime identity')
def test_prepared_linux_identity(suite, reporting, dut):
    identity = dut.linux.identity('smoke-identity')
    assert_linux_identity(identity, suite.expected, reporting)
