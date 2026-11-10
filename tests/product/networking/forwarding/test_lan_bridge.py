"""Functional LAN forwarding through the Router profile, not a throughput test."""
import json
from pathlib import Path
import allure
import pytest

pytestmark = pytest.mark.fone_platform('linux')


@pytest.fixture
def forwarding_topology(pytestconfig, reporting, request):
    path = pytestconfig.getoption('--forwarding-config')
    if not path:
        pytest.fail('Ethernet/Wi-Fi forwarding requires --forwarding-config with two independent data endpoints')
    with reporting.step('Load the explicitly provisioned forwarding topology'):
        topology = json.loads(Path(path).read_text())
    if 'switch' in topology:
        from fone_testing.infrastructure.equipment.mikrotik_switch.client import vlan_configuration
        settings = vlan_configuration(topology['switch'])
        switch = request.getfixturevalue('switch_vlans')
        switch.create(settings['vlan_id'], *settings.get('access_ports', []),
                      tagged_ports=settings.get('tagged_ports'))
    yield topology


@allure.epic('Networking')
@allure.feature('Ethernet and Wi-Fi LAN forwarding')
@pytest.mark.fone_metadata(
    component='Ethernet / Wi-Fi', suite='Forwarding', level='E2E',
    intent='Business', primary_system='Flipper One Device',
    systems=('Flipper One Device', 'CPU Linux', 'Network'), interfaces=('Ethernet', 'Wi-Fi'),
    release_lanes=('Regression', 'Nightly'), criticality='Core',
)
class TestLanBridge:
    @pytest.mark.parametrize('direction', ['ethernet-to-wifi', 'wifi-to-ethernet'])
    @allure.title('Router LAN forwards intact data: {direction}')
    def test_finite_payload_crosses_both_dut_interfaces(self, dut, forwarding_topology, direction, reporting):
        dut.forwarding.transfer(forwarding_topology, direction)
