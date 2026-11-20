"""Storage integrity workloads on the prepared Linux target."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure
from fone_testing.runtime.steps import step


class Storage(Component):
    @step('Write a {size_mib} MiB file to UFS and read it back with CRC32C')
    def integrity(self, *, size_mib=128, seconds=60, retain_reference=False):
        args = ['--size-mib', str(size_mib), '--timeout', str(seconds)]
        if retain_reference:
            self.context.storage_reference_requested = True
            args.append('--retain-reference')
        return self.context.dut.workloads._stage('storage', *args, timeout=seconds + 30)

    @step('Recalculate SHA-256 of the original UFS file after reboot')
    def verify_after_reboot(self, reference, boot_id):
        if boot_id == reference['boot_id']:
            raise Failure('The planned reboot did not change the UFS reference boot ID')
        return self.context.dut.workloads._stage(
            'storage-after-reboot', '--expected-boot-id', boot_id,
            '--expected-sha256', reference['sha256'], '--size-mib', str(reference['size_mib']),
            '--expected-uuid', reference['filesystem_uuid'], '--expected-fsroot', reference['filesystem_root'],
            '--expected-inode', str(reference['inode']), timeout=90)

    @step('Write and verify 1 MiB on the selected removable filesystem')
    def removable_integrity(self, mount=None):
        args = ('--storage-root', mount) if mount else ()
        return self.context.dut.workloads._stage('storage-removable', *args, timeout=105)
