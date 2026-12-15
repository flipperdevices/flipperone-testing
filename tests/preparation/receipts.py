"""Installation and lease-bound preparation receipts."""
from pathlib import Path
from fone_testing.infrastructure.lab.contracts import preparation_manifest
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


def _require(condition, detail):
    """Receipt checks also run in a plain CLI and must survive Python -O."""
    if not condition:
        raise AssertionError(detail)


@step('Verify the MCU write receipt, readback digest and installed firmware identity')
def assert_mcu_installation(candidate, receipt, reporting=None):
    report = receipt.get('report', {})
    _require(receipt.get('ok') is True and report.get('ok') is True, receipt)
    expected_manifest = preparation_manifest(candidate, receipt.get('symbols_rejection'))
    _require(report.get('manifest') == expected_manifest, receipt)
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


def installed_linux(initial):
    """Identity fo-lab read from the installed Linux before any write."""
    observed = initial.get('report', {}).get('versions', {}).get('linux', {})
    identity = {key: observed.get(key) for key in ('BUILD_ID', 'kernel', 'profile')}
    if any(not isinstance(value, str) or not value for value in identity.values()):
        raise Failure('fo-lab did not report the identity of the installed Linux')
    return identity


def verified_preparation(candidate, directory, lease):
    directory = Path(directory)
    binding = read_json(directory / 'lease-summary.json')
    if (not isinstance(binding.get('lease'), str) or not binding['lease']
            or binding['lease'] != lease.get('lease')):
        raise Failure('Prepared candidate belongs to a different or unknown lease')
    prepared = read_json(directory / 'prepared.json')
    initial = read_json(directory / 'initial.json')
    original_linux = installed_linux(initial) if 'linux' not in candidate else None
    assert_candidate_installation(candidate, prepared, original_linux)
    return initial, prepared, binding
