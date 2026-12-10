"""Product checks for storage."""
from fone_testing.sdk import Dut
import allure
import pytest
import os
from tests.linux.workloads.assertions import completed, require_baseline
from tests.linux.workloads.workload_parameters import WORKLOAD_PARAMETERS
from tests.fixtures.workloads import UfsWrite
from tests.linux.boot.assertions import completed_reboot
from fone_testing.pytest_plugin.resource_skips import UnavailableResource


storage_metadata = pytest.mark.fone_metadata(
    test_type='Non-functional',
    component='Storage',
    suite='Integrity',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Storage'),
    interfaces=('CLI',),
    release_lanes=('RC', 'Nightly', 'Regression'),
    criticality='Core',
)


def verified_ufs_reference(observed, reporting):
    with reporting.step('Require the result of the original UFS write'):
        assert observed is not None, 'No UFS write was recorded; run the write scenario first'
        assert observed.result is not None, observed.error or 'No UFS write result recorded'
    completed(observed.result, reporting)
    with reporting.step('Require the original UFS file reference'):
        reference = observed.result.get('reference')
        assert reference is not None, 'The UFS write did not retain a file reference'
    return reference


@allure.epic('Platform')
@allure.feature('UFS file integrity')
@storage_metadata
class TestStorageIntegrity:
    @allure.title('Verify UFS file write and CRC32C readback')
    @pytest.mark.fone_identity('bbef6afa84cae6a245bae89546a78467', testops_id=14922,
        legacy_full_name='tests.product.storage.test_integrity.TestStorageIntegrity#test_ufs_file_write_and_crc32c_read')
    def test_ufs_file_write_and_crc32c_read(self, workload_baseline, workload_observations, retained_ufs_storage, reporting):
        require_baseline(workload_baseline, reporting)
        with reporting.step('Write the original UFS reference and read it back with CRC32C'):
            assert workload_observations.reboot is None, 'The planned reboot already happened'
            observed = workload_observations.ufs_write = UfsWrite()
            try:
                selected = WORKLOAD_PARAMETERS['storage']
                observed.result = retained_ufs_storage.integrity(size_mib=selected['size_mib'],
                                  seconds=selected['budget_seconds'], retain_reference=True)
            except Exception as error:
                observed.error = str(error)
                raise
        verified_ufs_reference(observed, reporting)

    @allure.title('Verify the original UFS file checksum after the planned reboot')
    @pytest.mark.fone_identity('2e3a67733a9869cd59d287cf3be6d229', testops_id=16932,
        legacy_full_name='tests.product.storage.test_integrity.TestStorageIntegrity#test_ufs_file_persists_after_reboot')
    def test_ufs_file_persists_after_reboot(self, ufs_write, planned_reboot, reporting, dut: Dut):
        try:
            after = completed_reboot(planned_reboot, reporting)
            reference = verified_ufs_reference(ufs_write, reporting)
            with reporting.step('Verify a new Linux boot preceded the persistence read'):
                assert after.boot_id != reference['boot_id'], reference
            completed(dut.linux.storage.read_after_reboot(reference, after.boot_id), reporting)
        finally:
            dut.linux.storage.cleanup_reference()


@allure.epic('Platform')
@allure.feature('Removable storage integrity')
@storage_metadata
class TestRemovableStorageIntegrity:
    @allure.title('Verify file write and CRC32C readback on selected removable storage')
    @pytest.mark.fone_identity('07baa0cc779b1c039244f65fc53354ba', testops_id=17229,
        legacy_full_name='tests.product.storage.test_integrity.TestRemovableStorageIntegrity#test_removable_file_write_and_crc32c_read')
    def test_removable_file_write_and_crc32c_read(self, workload_baseline, reporting, dut: Dut):
        require_baseline(workload_baseline, reporting)
        result = dut.linux.storage.removable_integrity(os.getenv('FONE_NIGHTLY_REMOVABLE_MOUNT'))
        if (result['exit_code'] == 1 and result.get('status') == 'missing_removable'
                and not result.get('telemetry', {}).get('error')):
            raise UnavailableResource('SD card', result['error'])
        completed(result, reporting)
