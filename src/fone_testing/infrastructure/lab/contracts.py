"""Single-DUT lease and preparation contracts."""
from fone_testing.infrastructure.lab.lease import ssh_network
from fone_testing.runtime.errors import Failure


def network_from_lease(lease):
    """The SSH connection of a lease that grants only dut0, running Linux, with its control resources."""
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
    return ssh_network(dut)


def preparation_manifest(candidate, rejection=None):
    """Only legacy fo-lab rejects the extra symbols key before starting a write."""
    if rejection != {'ok': False, 'error': 'mcu: requires sha256, format, expect'}:
        return candidate
    mcu = candidate.get('mcu')
    if not isinstance(mcu, dict) or set(mcu) != {'sha256', 'format', 'expect', 'symbols'}:
        return candidate
    return {**candidate, 'mcu': {key: value for key, value in mcu.items() if key != 'symbols'}}
