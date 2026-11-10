"""Exclusive temporary Layer-2 resources; watchdog protects interrupted jobs."""
import pytest


@pytest.fixture
def switch_vlans(reporting):
    from fone_testing.infrastructure.equipment.mikrotik_switch import SwitchVLANs, SwitchTransport
    with SwitchVLANs(SwitchTransport.from_environment(), reporting=reporting) as switch:
        yield switch
