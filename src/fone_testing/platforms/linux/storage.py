"""Storage integrity workloads on the prepared Linux target."""
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step
from fone_testing.platforms.linux.workloads import STORAGE_REFERENCE, Workloads
from fone_testing.runtime.resources import DeviceResources


class Storage(Component):
    def __init__(self, resources: DeviceResources, workloads: Workloads):
        super().__init__(resources)
        self.workloads = workloads
        self._retained_reference = False

    @step('Write a {size_mib} MiB file to UFS and read it back with CRC32C')
    def integrity(self, *, size_mib: int, seconds: int, retain_reference=False):
        args = ['--size-mib', str(size_mib), '--timeout', str(seconds)]
        if retain_reference:
            # Cleanup is needed even if writing the reference is interrupted.
            self.resources.remote_evidence_excludes.add('results/' + STORAGE_REFERENCE)
            self._retained_reference = True
            args.append('--retain-reference')
        return self.workloads.run('storage', *args, timeout=seconds + 30)

    def cleanup_reference(self):
        if self._retained_reference:
            with self.step('Remove the retained UFS reference file'):
                self.resources.shell.run(
                    ['sudo', '-n', 'rm', '-f', '--', self.resources.remote + '/results/' + STORAGE_REFERENCE],
                    'clean-storage-reference', timeout=30, purpose='cleanup')
            self._retained_reference = False

    @step('Recalculate SHA-256 of the original UFS file after reboot')
    def read_after_reboot(self, reference, boot_id):
        return self.workloads.run(
            'storage-after-reboot', '--expected-boot-id', boot_id,
            '--expected-sha256', reference['sha256'], '--size-mib', str(reference['size_mib']),
            '--expected-uuid', reference['filesystem_uuid'], '--expected-fsroot', reference['filesystem_root'],
            '--expected-inode', str(reference['inode']), timeout=90)

    @step('Write and verify 1 MiB on the selected removable filesystem')
    def removable_integrity(self, mount=None):
        args = ('--storage-root', mount) if mount else ()
        return self.workloads.run('storage-removable', *args, timeout=105)
