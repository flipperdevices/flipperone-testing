"""MCU image write and readback verification."""
import allure
import pytest
from tests.preparation.receipts import assert_mcu_installation


@allure.epic('Boot & Profiles')
@allure.feature('MCU image write verification')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Firmware',
    suite='Installation',
    level='Component',
    intent='Technical',
    primary_system='MCU Firmware',
    systems=('MCU Firmware',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestMcuImageWrite:
    @allure.title('Verify the MCU image was written and read back')
    @pytest.mark.fone_identity('b206573e1bfb09b266529010a43817a9', testops_id=14930,
        legacy_full_name='tests.product.firmware.test_installation.TestMcuImageWrite#test_mcu_firmware_write_is_verified')
    def test_mcu_firmware_write_is_verified(self, reporting, candidate_preparation):
        receipt = candidate_preparation.mcu_installation()
        assert_mcu_installation(candidate_preparation.suite.candidate, receipt, reporting)
