"""Linux runtime identity checks."""
import re

from fone_testing.runtime.steps import step


@step('Compare Linux build, kernel and profile with the expected runtime')
def assert_linux_identity(identity, expected, reporting):
    observed = identity.as_dict()
    reporting.attach_json('Linux identity comparison', {'expected': expected, 'observed': observed})
    assert identity.arch == 'aarch64', f'Expected AArch64 Linux; observed {identity.arch}'
    for name in ('BUILD_ID', 'kernel', 'profile'):
        assert isinstance(expected.get(name), str) and expected[name], f'Missing prepared Linux identity: {name}'
        assert observed[name] == expected[name], f'{name}: expected {expected[name]!r}, observed {observed[name]!r}'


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


def _require(condition, detail):
    """Receipt checks also run in a plain CLI and must survive Python -O."""
    if not condition:
        raise AssertionError(detail)


@step('Verify the MCU write receipt, readback digest and installed firmware identity')
def assert_mcu_installation(candidate, receipt, reporting=None):
    report = receipt.get('report', {})
    _require(receipt.get('ok') is True and report.get('ok') is True, receipt)
    _require(report.get('manifest') == candidate, receipt)
    writes = [row for row in report.get('steps', []) if row.get('name') == 'flash-mcu']
    _require(len(writes) == 1, writes)
    _require(writes[0].get('result', {}).get('verified') is True, writes)
    _require(writes[0]['result'].get('sha256') == candidate['mcu']['sha256'], writes)
    observed = report.get('versions', {}).get('mcu', {})
    for key, expected in candidate['mcu']['expect'].items():
        _require(expected is not None and observed.get(key) == expected, (key, expected, observed))


@step('Verify the installation returned the selected Linux image and preserved the required profiles')
def assert_candidate_installation(candidate, receipt, installed_linux=None, reporting=None):
    if 'mcu' in candidate:
        assert_mcu_installation(candidate, receipt, reporting)
    else:
        _require(receipt.get('ok') is True and receipt.get('report', {}).get('ok') is True, receipt)
        _require(receipt['report'].get('manifest') == candidate, receipt)
    report = receipt['report']
    _require(report.get('state') == 'linux', report)
    observed = report.get('versions', {}).get('linux', {})
    expected = candidate['linux']['expect'] if 'linux' in candidate else installed_linux
    for name in ('BUILD_ID', 'kernel', 'profile'):
        _require(expected.get(name) and observed.get(name) == expected[name], (expected, observed))
    writes = [row for row in report.get('steps', []) if row.get('name') == 'flash-linux']
    if 'linux' in candidate:
        _require(len(writes) == 1, writes)
        result = writes[0].get('result', {})
        _require(result.get('verified') is True and result.get('sha256') == candidate['linux']['sha256'], result)
        if candidate['linux'].get('profiles') is not None:
            _require(result.get('profiles') == candidate['linux']['profiles'], result)
    else:
        _require(not writes, writes)
