"""Linux initialization tests for boot."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Real-time clock initialization')
@pytest.mark.fone_metadata(
    component='Boot',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
class TestClockInitialization:
    @allure.title('Verify the RTC driver and readable date')
    def test_rtc_initialized(self, devices, reporting):
        rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563', reporting=reporting)
        assert rtc['devnode'] and rtc['date'], f'RTC device/date unavailable: {rtc}'

    @allure.title('Verify the RTC agrees with the system clock')
    def test_rtc_matches_system_clock(self, devices, reporting):
        rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563', reporting=reporting)
        assert rtc['since_epoch'] is not None, f'RTC time unreadable: {rtc}'
        drift = rtc['since_epoch'] - rtc['system_epoch']
        assert abs(drift) <= 300, f'RTC differs from the system clock by {drift} s'
