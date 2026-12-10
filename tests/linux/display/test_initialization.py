"""Linux initialization tests for display."""
import allure
import pytest
from tests.linux.assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('FlipCTL')
@allure.feature('Built-in display initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Display',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestDisplayInitialization:
    @allure.title('Verify the display driver and connected panel mode')
    @pytest.mark.fone_identity('ea2a2b82283f417bd6db4cc78311dd8e', testops_id=14942,
        legacy_full_name='tests.product.display.test_initialization.TestDisplayInitialization#test_display_initialized')
    def test_display_initialized(self, devices, reporting):
        card = require(devices['drm'], 'Built-in SPI display', driver='flipper_one_display', reporting=reporting)
        with reporting.step('Verify the DRM device node exists and a connected panel offers the 256x144 mode'):
            assert card['devnode'], f'DRM device node missing: {card}'
            assert any(c['status'] == 'connected' and '256x144' in c['modes'] for c in card['connectors']), card
