import socket

import pytest
from labgrid.driver import SSHDriver
from labgrid.exceptions import NoResourceFoundError
from labgrid.resource import NetworkService


def test_ssh_uname(dut0):
    try:
        net = dut0.get_resource(NetworkService, wait_avail=False)
    except NoResourceFoundError:
        pytest.skip("this DUT has no network in the lease")
    try:
        with socket.create_connection((net.address, net.port), timeout=3):
            pass
    except OSError as e:
        pytest.skip(f"DUT Linux at {net.address}:{net.port} does not answer ({e})")
    ssh = dut0.get_driver(SSHDriver)
    out = ssh.run_check("uname -a")
    print(out)
    assert out and "Linux" in out[0]
