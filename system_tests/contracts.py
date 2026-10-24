"""Shared preparation and runtime contracts."""
import ipaddress
import re
from .artifacts import read_json
from .errors import Failure

def require_identity(expected, actual):
    for key in ('BUILD_ID', 'kernel', 'profile'):
        if actual.get(key) != expected[key]:
            raise Failure(f'{key}: expected {expected[key]!r}, observed {actual.get(key)!r}')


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


def network_from_lease(path):
    lease = read_json(path)
    duts = lease.get('duts', [])
    if len(duts) != 1 or duts[0].get('name') != 'dut0':
        raise Failure('nightly requires exactly one leased dut0')
    dut = duts[0]
    if dut.get('state') != 'linux':
        raise Failure('lease is not prepared for Linux')
    for required in ('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli'):
        if required not in dut.get('uarts', {}):
            raise Failure(f'missing leased UART: {required}')
    if 'dut' not in dut.get('usb', {}):
        raise Failure('DUT USB was not leased')
    network = dut.get('network', {})
    ipaddress.ip_address(network.get('address', ''))
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', network.get('username', '')):
        raise Failure('invalid lease SSH username')
    return lease, network


def check_iperf(data, minimum_seconds=None):
    if data.get('error'):
        raise Failure(f'iperf3: {data["error"]}')
    for side in ('sum_sent', 'sum_received'):
        result = data.get('end', {}).get(side, {})
        if result.get('bytes', 0) <= 0 or result.get('bits_per_second', 0) <= 0:
            raise Failure(f'iperf3 returned no successful {side} traffic')
        if minimum_seconds is not None and result.get('seconds', 0) < minimum_seconds:
            raise Failure(f'iperf3 {side} stopped before the required measurement interval')
