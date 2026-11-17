"""Product checks for storage."""
import os

import allure
import pytest


@allure.epic('Platform')
@allure.feature('UFS file integrity')
@pytest.mark.fone_metadata(
    component='Storage',
    suite='Integrity',
    level='Component',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Storage'),
    interfaces=('CLI',),
    release_lanes=('Nightly', 'Regression'),
    criticality='Core',
)
class TestStorageIntegrity:
    @allure.title('Verify UFS file write and CRC32C readback')
    def test_ufs_file_write_and_crc32c_read(self, suite, reporting, dut):
        result = dut.storage.integrity(size_mib=128, seconds=60, retain_reference=True)
        suite.storage_reference = result['reference']
        if mount := os.getenv('FONE_NIGHTLY_REMOVABLE_MOUNT'):
            dut.storage.removable_integrity(mount)

    @allure.title('Verify the original UFS file checksum after the planned reboot')
    def test_ufs_file_persists_after_reboot(self, suite, reporting, dut):
        with reporting.step('Require the original UFS reference and the boot recovered after restart'):
            reference = getattr(suite, 'storage_reference', None)
            assert reference is not None, 'No verified UFS reference file from before the reboot'
            reboot = getattr(suite, 'after_reboot', None)
            assert reboot is not None, 'The planned reboot did not return the selected Linux candidate'
        dut.storage.verify_after_reboot(reference, reboot.boot_id)
