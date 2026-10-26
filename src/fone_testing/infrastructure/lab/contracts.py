"""Prepared single-DUT lease validation."""
import ipaddress
import re
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure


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
