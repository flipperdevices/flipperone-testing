"""Critical faults observed across the current lease's product scenarios."""
import allure
import pytest

from fone_testing.sdk import Lab, DeviceResources
from fone_testing.pytest_plugin.fixtures.runtime import AfterTeardown


@allure.epic('Platform')
@allure.feature('Console diagnostics')
@allure.title('Verify no critical console faults occurred during the product scenarios')
@pytest.mark.fone_identity('e2e.console.no-critical-faults')
@pytest.mark.fone_platform('mcu')
@pytest.mark.fone_metadata(
    test_type='Non-functional', component='System diagnostics', suite='Stability',
    level='Integration', intent='Technical', primary_system='Flipper One Device',
    systems=('Flipper One Device', 'CPU Linux', 'MCU Firmware'), interfaces=('UART',),
    release_lanes=('RC', 'Nightly', 'Regression'), criticality='Core')
def test_no_critical_console_faults(lab: Lab, environment: DeviceResources, reporting, after_teardown: AfterTeardown):
    def check_final_console():
        evidence = lab.console_evidence(directory=environment.output / 'diagnostics' / 'console-final')
        with reporting.step('Verify the final leased console streams contain no critical fault events'):
            faults = evidence['faults']
            reporting.attach_json('Critical console faults', faults)
            assert not faults, faults
    after_teardown(check_final_console)
