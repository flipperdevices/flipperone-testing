"""Haptic feedback driven by the MCU firmware test command."""
import allure
import pytest


pytestmark = pytest.mark.fone_platform('mcu')

HAPTIC_EFFECT = 47  # DRV2605L Buzz 1, 100 %


@allure.epic('Device Controls')
@allure.feature('MCU haptic feedback')
@pytest.mark.fone_metadata(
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
    @allure.title('Verify the MCU plays a haptic test effect')
    def test_haptic_effect_plays(self, reporting, dut, checkpoint):
        result = dut.firmware.haptic(HAPTIC_EFFECT, 300, checkpoint=checkpoint)
        assert result['status'] == 0, f'MCU haptic test reported RET: {result["status"]}'
