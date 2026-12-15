"""Shared Linux workload installation, dispatch and diagnostic protocol."""
import os
from pathlib import Path
import shlex
import shutil
import tarfile

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.artifacts import read_json
from fone_testing.runtime.component import Component
from fone_testing.runtime.steps import step


# The standalone runner uses this filename for the retained UFS fixture.
STORAGE_REFERENCE = ".storage-reference.bin"


class Workloads(Component):
    @step('Read the workload bundle manifest and file checksums')
    def bundle(self, tools_dir: Path) -> dict:
        ctx = self.resources
        tools_dir = Path(tools_dir).resolve()
        tools_manifest = read_json(tools_dir / 'manifest.json')
        shutil.copyfile(tools_dir / 'manifest.json', ctx.output / 'tools-manifest.json')
        # The build creates this checksum list for the complete staged runtime.
        ctx.commands.run(['sha256sum', '-c', 'SHA256SUMS'], 'tools-checksums', cwd=tools_dir, timeout=120)
        return tools_manifest

    @step('Install verified workload tools on Linux')
    def install(self, tools_dir: Path, *, runner: Path, support_files: tuple[Path, ...] = ()) -> None:
        ctx = self.resources
        tools_dir = Path(tools_dir).resolve()
        archive = Path(os.getenv('RUNNER_TEMP', '/tmp')) / ('nightly-tools-' + ctx.run_id + '.tar.gz')
        try:
            with self.step('Pack the workload tools and the DUT runner'):
                with tarfile.open(archive, 'w:gz') as tar:
                    tar.add(tools_dir, arcname='tools')
                    tar.add(runner, arcname='dut_runner.py')
                    for source in support_files:
                        tar.add(source, arcname=source.name)
            ctx.remote_evidence_excludes.update(('tools', 'dut_runner.py', *(source.name for source in support_files)))
            ctx.remote_created = True
            with self.step('Upload and extract the tools on the DUT'):
                ctx.shell.extract(archive, ctx.remote, 'upload-tools', timeout=240)
            with self.step('Verify passwordless sudo on the DUT'):
                ctx.shell.run(['sudo', '-n', 'true'], 'sudo-preflight')
            with self.step('Verify tool checksums and versions on the DUT'):
                ctx.shell.script('cd ' + shlex.quote(ctx.remote + '/tools')
                         + ' && sha256sum -c --quiet SHA256SUMS'
                         + ' && bin/stress-ng --version && bin/fio --version && bin/iperf3 --version',
                         'dut-tools-preflight', timeout=120)
        finally:
            archive.unlink(missing_ok=True)

    def run(self, name: str, *extra: str, timeout: int = 650) -> dict:
        ctx = self.resources
        argv = ['sudo', '-n', 'env', f'PATH={ctx.remote}/tools/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'python3', ctx.remote + '/dut_runner.py', '--output', ctx.remote + '/results', name, *extra]
        if name == 'storage-removable':
            argv[2:2] = ['unshare', '--mount', '--propagation', 'private']
        label = 'dut-' + name
        # The report shows the runner's stage; its results directory is in the log.
        response = ctx.shell.run(argv, label, timeout, check=False, shown=['dut_runner.py', name, *extra])
        value = json_reply(response.stdout, label)
        if ctx.reporting is not None:
            # Only this locally authored runner's structured result is attached.
            # fo prepare/state and UART responses are deliberately excluded.
            ctx.reporting.attach_json('DUT workload result', value)
        return {**value, 'exit_code': response.returncode}

    @step('Record the workload baseline')
    def baseline(self):
        return self.run('baseline', timeout=90)

    @step('Read Linux kernel health after workloads or reboot')
    def health(self, *, expected_boot_id=None):
        args = ('--expected-boot-id', expected_boot_id) if expected_boot_id else ()
        return self.run('final-check', *args, timeout=90)

    @step('Run the CPU computation workload')
    def cpu(self, *, seconds: int) -> dict:
        return self.run('cpu', '--seconds', str(seconds), timeout=seconds + 40)

    @step('Run RAM stress and a complete memory integrity pass')
    def memory(self, *, memory: str, iterations: int, seconds: int) -> dict:
        return self.run('memory', '--memory', memory, '--iterations', str(iterations), '--timeout', str(seconds), timeout=seconds + 30)

    @step('Execute kernel selftest {binary}')
    def selftest(self, binary: str) -> dict:
        self.attach('Selected kernel selftest', {'binary': binary})
        return self.run('selftests', '--selftest-dir', self.resources.remote + '/tools/selftests', '--test', binary, timeout=160)
