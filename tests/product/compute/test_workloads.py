"""Product checks for compute."""
import allure
import pytest
from fone_testing.execution.profiles import CPU_ADMISSION_SECONDS
from fone_testing.runtime.errors import Failure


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
    def test_cpu_stress_verification(self, suite, reporting, dut):
        if suite.remaining(CPU_ADMISSION_SECONDS) < CPU_ADMISSION_SECONDS:
            raise Failure('insufficient overall budget: mandatory workloads require a 15-minute reserve')
        dut.compute.cpu(seconds=120)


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
    def test_ram_stress_and_complete_integrity_pass(self, reporting, dut):
        dut.compute.memory(memory='16M', iterations=1, seconds=60)
