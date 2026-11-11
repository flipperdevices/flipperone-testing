"""The fo-lab lease file: where it is, which DUT it grants and how to reach it."""
import os

from fone_testing.infrastructure.transports.commands import check_ssh_target
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.errors import Failure

DEFAULT_LEASE_PATH = '/run/fo/lease.json'


def lease_path():
    """The lease file named by FO_LEASE, read from the environment on every call."""
    return os.environ.get('FO_LEASE', DEFAULT_LEASE_PATH)


def read_lease():
    return read_json(lease_path())


def leased_dut(lease):
    """The lease entry of dut0, or an empty entry when the lease does not grant it."""
    return next((dut for dut in lease.get('duts', []) if dut.get('name') == 'dut0'), {})


def lease_passwords(lease):
    """The SSH password of every leased DUT; an entry without one is skipped."""
    passwords = []
    for dut in lease.get('duts', []):
        network = dut.get('network') if isinstance(dut, dict) else None
        password = network.get('password') if isinstance(network, dict) else None
        if isinstance(password, str) and password:
            passwords.append(password)
    return passwords


def ssh_network(dut):
    """The SSH connection the lease grants for one DUT, checked before it reaches a command line."""
    network = dut.get('network')
    if not isinstance(network, dict) or not network.get('address') or not network.get('username'):
        raise Failure('The lease has no SSH connection for the DUT')
    check_ssh_target(network['address'], network['username'])
    return network
