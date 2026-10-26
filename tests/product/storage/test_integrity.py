"""Product checks for storage."""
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
    def test_ufs_file_write_and_crc32c_read(self, reporting, dut):
        dut.storage.integrity(size_mib=128, seconds=60)
