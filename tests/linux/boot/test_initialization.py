"""Linux initialization tests for boot."""
import allure
import pytest
from tests.linux.assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Boot & Profiles')
@allure.feature('Real-time clock initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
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
    @allure.title('Verify the RTC is initialized and agrees with the system clock')
    @pytest.mark.fone_identity('410d5bcb86603a2a866cddbb78270223', testops_id=14944,
        legacy_full_name='tests.product.boot.test_initialization.TestClockInitialization#test_rtc_initialized')
    def test_rtc_initialized(self, devices, reporting):
        rtc = require(devices['rtc'], 'HYM8563 RTC', driver='rtc-hym8563', reporting=reporting)
        with reporting.step('Verify the RTC device node exists and its date and time are readable'):
            assert rtc['devnode'] and rtc['date'], f'RTC device/date unavailable: {rtc}'
            assert rtc['since_epoch'] is not None, f'RTC time unreadable: {rtc}'
        with reporting.step('Verify the RTC is within 300 s of the system clock'):
            drift = rtc['since_epoch'] - rtc['system_epoch']
            assert abs(drift) <= 300, f'RTC differs from the system clock by {drift} s'
