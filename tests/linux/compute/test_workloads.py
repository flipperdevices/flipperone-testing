"""Product checks for compute."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.linux.workloads.assertions import completed, require_baseline
from tests.linux.workloads.workload_parameters import WORKLOAD_PARAMETERS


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
    @pytest.mark.fone_identity('12cae9b98210ea0a2f668442369d93c0', testops_id=14940,
        legacy_full_name='tests.product.compute.test_workloads.TestCpuWorkload#test_cpu_stress_verification')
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
    @pytest.mark.fone_identity('87c8be3b8449d6d2d8f1bb25243c510c', testops_id=14935,
        legacy_full_name='tests.product.compute.test_workloads.TestMemoryWorkload#test_ram_stress_and_complete_integrity_pass')
    def test_ram_stress_and_complete_integrity_pass(self, workload_baseline, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        selected = WORKLOAD_PARAMETERS['memory']
        completed(dut.linux.workloads.memory(memory=str(selected['memtester_mib']) + 'M',
                  iterations=selected['memtester_iterations'], seconds=selected['budget_seconds']), reporting)
