"""Linux candidate installation verification."""
import allure
import pytest
from tests.preparation.receipts import assert_candidate_installation


@allure.epic('Boot & Profiles')
@allure.feature('Firmware candidate installation')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Firmware',
    suite='Installation',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'MCU Firmware', 'Storage'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestCandidateInstallation:
    @allure.title('Prepare and verify the selected firmware candidate')
    @pytest.mark.fone_identity('ee7378ea7ae18cba4e8562b10147a97c', testops_id=14926,
        legacy_full_name='tests.product.firmware.test_installation.TestCandidateInstallation#test_candidate_installation_is_verified')
    def test_candidate_installation_is_verified(self, reporting, candidate_preparation):
        receipt = candidate_preparation.install_candidate()
        ctx = candidate_preparation.suite
        assert_candidate_installation(ctx.candidate, receipt, ctx.expected, reporting)
