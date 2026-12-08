"""Product checks for compute."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.product.workload_assertions import completed, require_baseline
from tests.product.workload_parameters import WORKLOAD_PARAMETERS


@allure.epic('Platform')
@allure.feature('CPU computation under load')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='CPU',
    suite='Stability',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestCpuWorkload:
    @allure.title('Verify CPU computation under stress')
    def test_cpu_stress_verification(self, workload_baseline, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        completed(dut.linux.workloads.cpu(seconds=WORKLOAD_PARAMETERS['cpu']['seconds']), reporting)


@allure.epic('Platform')
@allure.feature('Memory integrity under load')
@pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='RAM',
    suite='Integrity',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestMemoryWorkload:
    @allure.title('Verify RAM stress and a complete integrity pass')
    def test_ram_stress_and_complete_integrity_pass(self, workload_baseline, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        selected = WORKLOAD_PARAMETERS['memory']
        completed(dut.linux.workloads.memory(memory=str(selected['memtester_mib']) + 'M',
                  iterations=selected['memtester_iterations'], seconds=selected['budget_seconds']), reporting)
