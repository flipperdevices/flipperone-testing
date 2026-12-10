"""Product checks for ethernet."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.linux.networking.ethernet.assertions import check_iperf
from tests.linux.workloads.workload_parameters import WORKLOAD_PARAMETERS


@allure.epic('Networking')
@allure.feature('Ethernet traffic')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Ethernet',
    suite='Connectivity',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Network', 'Ethernet'),
    interfaces=('CLI', 'Ethernet'),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestEthernetTraffic:
    @pytest.mark.parametrize('direction', WORKLOAD_PARAMETERS['network']['directions'])
    @allure.title('Ethernet transfer: {direction}')
    @pytest.mark.fone_identity('61068b9cca0cca2493d6eee78641a16a', testops_id=14937,
        legacy_full_name='tests.product.networking.ethernet.test_traffic.TestEthernetTraffic#test_ethernet_transfer')
    def test_ethernet_transfer(self, direction, reporting, dut: Dut):
        selected = WORKLOAD_PARAMETERS['network']
        seconds = selected['seconds_per_direction']
        result = dut.linux.ethernet.transfer(direction, seconds=seconds, streams=selected['streams'])
        with reporting.step(f'Verify both endpoints completed the {seconds} s transfer and counted traffic'):
            assert result['exit_code'] == result['server_exit_code'] == 0, result
            check_iperf(result['measurements'], minimum_seconds=seconds - 1)
