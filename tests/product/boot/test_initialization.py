"""Linux initialization tests for boot."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fo_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


class TestClockInitialization:
    @allure.epic('Boot & Profiles')
    @allure.feature('Real-time clock initialization')
    @pytest.mark.fo_metadata(
        component='Boot', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='Core',
    )
    @allure.title('Verify the RTC driver and readable date')
    def test_rtc_initialized(self, devices, reporting):
        rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563', reporting=reporting)
        assert rtc['devnode'] and rtc['date'], f'RTC device/date unavailable: {rtc}'
