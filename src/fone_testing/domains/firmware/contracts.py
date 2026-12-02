"""Selected candidate installation verification."""
from fone_testing.runtime.errors import Failure
from fone_testing.domains.boot.contracts import require_identity


def check_prepare(candidate, response):
    if response.get('ok') is not True:
        raise Failure('managed installation failed')
    report = response.get('report', {})
    if report.get('ok') is not True or report.get('state') != 'linux':
        raise Failure('installation did not verify Linux readiness')
    if report.get('manifest') != candidate:
        raise Failure('installation report does not match selected candidate')
    require_identity(candidate['linux']['expect'], report.get('versions', {}).get('linux', {}))
    writes = [s for s in report.get('steps', []) if s.get('name') == 'flash-linux']
    if len(writes) != 1 or writes[0].get('result', {}).get('verified') is not True:
        raise Failure('missing verified Linux write')
    if writes[0]['result'].get('sha256') != candidate['linux']['sha256']:
        raise Failure('written archive digest does not match candidate')
    profiles = candidate['linux'].get('profiles')
    if profiles is not None and writes[0]['result'].get('profiles') != profiles:
        raise Failure('fo-lab did not install the profiles the candidate lists: ' + ', '.join(profiles))


def installed_linux(initial):
    """Identity of the Linux the stand already runs, as fo-lab read it before any write."""
    observed = initial.get('report', {}).get('versions', {}).get('linux', {})
    identity = {key: observed.get(key) for key in ('BUILD_ID', 'kernel', 'profile')}
    if any(not isinstance(value, str) or not value for value in identity.values()):
        raise Failure('fo-lab did not report the identity of the installed Linux')
    return identity


def check_mcu_only_prepare(candidate, response, linux):
    """An MCU-only write leaves the stand's own Linux running and unchanged."""
    check_mcu_prepare(candidate, response)
    report = response['report']
    if report.get('state') != 'linux' or any(s.get('name') == 'flash-linux' for s in report.get('steps', [])):
        raise Failure('MCU-only installation did not return to the installed Linux')
    require_identity(linux, report.get('versions', {}).get('linux', {}))


def check_mcu_prepare(candidate, response):
    report = response.get('report', {})
    writes = [step for step in report.get('steps', []) if step.get('name') == 'flash-mcu']
    if (response.get('ok') is not True or report.get('ok') is not True
            or report.get('manifest') != candidate or len(writes) != 1
            or writes[0].get('result', {}).get('verified') is not True
            or writes[0]['result'].get('sha256') != candidate['mcu']['sha256']):
        raise Failure('MCU write/readback verification is missing or mismatched')
    observed = report.get('versions', {}).get('mcu', {})
    if any(observed.get(k) != v for k, v in candidate['mcu']['expect'].items()):
        raise Failure('Installed MCU does not match the selected dev identity')
