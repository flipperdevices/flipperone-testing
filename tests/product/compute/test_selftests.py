"""Product checks for compute."""
import allure
import pytest
from fone_testing.domains.compute.selftests import SELFTESTS


@allure.epic('Platform')
@allure.feature('Linux kernel selftests')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='Kernel',
    suite='Selftests',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux',),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)
class TestKernelSelftests:
    @pytest.mark.parametrize('binary', SELFTESTS, ids=lambda value: value.rsplit('/', 1)[-1])
    @allure.title('Kernel selftest: {binary}')
    def test_kernel_selftest(self, binary, reporting, dut):
        dut.compute.selftest(binary)
