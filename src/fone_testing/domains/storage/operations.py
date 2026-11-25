"""Storage integrity workloads on the prepared Linux target."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


# The retained UFS reference in the DUT's results/: the storage stages read it under this name,
# collect leaves it out of the evidence and the cleanup removes it.
STORAGE_REFERENCE = '.storage-reference.bin'


class Storage(Component):
    @step('Write a {size_mib} MiB file to UFS and read it back with CRC32C')
    def integrity(self, *, size_mib=128, seconds=60, retain_reference=False):
        if retain_reference:
            self.context.storage_reference_requested = True
        return self.context.dut.workloads._stage(
            'storage', request={'size_mib': size_mib, 'timeout': seconds, 'retain_reference': retain_reference,
                                'reference_name': STORAGE_REFERENCE}, timeout=seconds + 30)

    @step('Recalculate SHA-256 of the original UFS file after reboot')
    def verify_after_reboot(self, reference, boot_id):
        if boot_id == reference['boot_id']:
            raise Failure('The planned reboot did not change the UFS reference boot ID')
        return self.context.dut.workloads._stage(
            'storage-after-reboot', request={
                'expected_boot_id': boot_id, 'expected_sha256': reference['sha256'],
                'expected_uuid': reference['filesystem_uuid'], 'expected_fsroot': reference['filesystem_root'],
                'expected_inode': reference['inode'], 'size_mib': reference['size_mib'],
                'reference_name': STORAGE_REFERENCE}, timeout=90)

    @step('Write and verify 1 MiB on the selected removable filesystem')
    def removable_integrity(self, mount=None):
        return self.context.dut.workloads._stage('storage-removable', request={'storage_root': mount} if mount else None,
                                                 timeout=105)
