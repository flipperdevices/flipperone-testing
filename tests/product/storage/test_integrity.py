"""Product checks for storage."""
import allure
import pytest
from fone_testing.execution.profiles import removable_mount
from fone_testing.pytest_plugin.resource_skips import MissingRemovableMedia
from fone_testing.runtime.errors import RemovableStorageUnavailable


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


@allure.epic('Platform')
@allure.feature('UFS file integrity')
@storage_metadata
class TestStorageIntegrity:
    @allure.title('Verify UFS file write and CRC32C readback')
    def test_ufs_file_write_and_crc32c_read(self, suite, reporting, dut):
        result = dut.storage.integrity(size_mib=128, seconds=60, retain_reference=True)
        suite.storage_reference = result['reference']

    @allure.title('Verify the original UFS file checksum after the planned reboot')
    def test_ufs_file_persists_after_reboot(self, suite, reporting, dut):
        with reporting.step('Require the original UFS reference and the boot recovered after restart'):
            reference = getattr(suite, 'storage_reference', None)
            assert reference is not None, 'No verified UFS reference file from before the reboot'
            reboot = getattr(suite, 'after_reboot', None)
            assert reboot is not None, 'The planned reboot did not return the selected Linux candidate'
        dut.storage.verify_after_reboot(reference, reboot.boot_id)


@allure.epic('Platform')
@allure.feature('Removable storage integrity')
@storage_metadata
class TestRemovableStorageIntegrity:
    @allure.title('Verify file write and CRC32C readback on selected removable storage')
    def test_removable_file_write_and_crc32c_read(self, reporting, dut):
        try:
            dut.storage.removable_integrity(removable_mount())
        except RemovableStorageUnavailable as error:
            raise MissingRemovableMedia(str(error)) from error
