"""Acceptance of a haptic request by the MCU service; no physical feedback measurement."""
from fone_testing.sdk import Dut
import allure
import pytest


pytestmark = pytest.mark.fone_platform('mcu')

HAPTIC_EFFECT = 47  # DRV2605L Buzz 1, 100 %


@allure.epic('Device Controls')
@allure.feature('MCU haptic feedback')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Haptics',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='MCU Firmware',
    systems=('MCU Firmware', 'Flipper One Device'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestMcuHaptic:
    @allure.title('Verify the MCU haptic service accepts an effect request')
    @pytest.mark.fone_identity('2a69f494864bac8dcb7eb76b3cb29859', testops_id=15269,
        legacy_full_name='tests.product.controls.test_mcu_haptic.TestMcuHaptic#test_haptic_request_accepted')
    def test_haptic_request_accepted(self, reporting, dut: Dut, checkpoint, begin_mcu_observations):
        begin_mcu_observations()
        # RET: 0 confirms initialization and enqueueing, not I2C playback completion or vibration.
        result = dut.mcu.haptic(HAPTIC_EFFECT, 300, checkpoint=checkpoint)
        with reporting.step('Verify the MCU accepted the request with RET: 0'):
            assert result['status'] == 0, f'MCU haptic test reported RET: {result["status"]}'
