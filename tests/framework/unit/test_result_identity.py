"""Historical result identities remain compatible with existing exports."""
import pytest
from fone_testing.reporting.evidence.sanitize import Sanitizer


@pytest.mark.parametrize('current,stable', [
    ('tests.integration.test_nightly.TestMcuBefore#test_mcu_runtime',
     'tests.nightly.test_linux.TestMcuBefore#test_mcu_runtime'),
    ('tests.linux.test_devices.TestLinuxDevices#test_ufs_initialized',
     'tests.preparation.test_linux_devices#test_ufs_initialized')])
def test_suite_move_preserves_existing_allure_history(current, stable):
    sanitizer = Sanitizer()
    old = sanitizer.clean_result({'fullName': stable, 'parameters': [{'name':'suite','value':'nightly-linux'}]})
    new = sanitizer.clean_result({'fullName': current, 'parameters': [{'name':'suite','value':'nightly-linux'}]})
    assert new['fullName'] == stable
    assert new['historyId'] == old['historyId']
