"""Temporary owned AP resources and Wi-Fi fixture aliases."""
import pytest


@pytest.fixture
def wifi_aps(reporting):
    """Exclusive temporary AP controller; router TTL survives a killed job."""
    from fone_testing.infrastructure.equipment.mikrotik import MikroTik, SSHTransport
    with MikroTik(SSHTransport.from_environment(), register_secret=reporting.register_secret,
                  reporting=reporting) as router:
        yield router


@pytest.fixture
def wifi_client(dut):
    """Convenience fixture for the shared Wi-Fi component."""
    return dut.wifi
