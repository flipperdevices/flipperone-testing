"""Product checks for compute."""
from fone_testing.sdk import Dut
import allure
import pytest
from tests.linux.workloads.assertions import completed, require_baseline
from tests.linux.compute.selftests import SELFTESTS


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
    @pytest.mark.fone_identity('8396ce3648cf41611557921eb7ac60c0', testops_id=14936,
        legacy_full_name='tests.product.compute.test_selftests.TestKernelSelftests#test_kernel_selftest')
    def test_kernel_selftest(self, binary, workload_baseline, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        completed(dut.linux.workloads.selftest(binary), reporting)
