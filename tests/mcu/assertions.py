"""MCU firmware identity, embedded results and uptime continuity."""
import re
from fone_testing.runtime.steps import step


@step('Compare MCU firmware and hardware identity with the prepared runtime')
def assert_mcu_identity(value, expected, uid, reporting=None):
    assert re.fullmatch(r'[0-9a-f]{7,40}', str(value.get('rp2350_firmware_commit'))), value
    assert value.get('rp2350_firmware_commit_dirty') == 'false', value
    assert value.get('rp2350_firmware_target') == '2', value
    for key, wanted in expected.items():
        assert wanted is not None and value.get(key) == wanted, (key, wanted, value)
    assert re.fullmatch(r'[0-9a-f]{16}', str(uid)) and value.get('rp2350_hardware_uid') == uid, value


@step('Verify the MCU embedded tests explicitly passed with all required groups and no failure lines')
def assert_embedded_tests(value, reporting):
    assert value['status'] == 'passed', value
    assert not value['failures'], value
    for prefix in ('test_test_', 'cb_', 'nvm_', 'clay_'):
        assert any(case.startswith(prefix) for case in value['executed_cases']), prefix


def continuous_uptime(before, after, elapsed):
    assert elapsed >= 0 and 0 <= after - before and abs((after - before) - elapsed) <= 5, (
        'MCU uptime discontinuity: possible unexpected reset')
