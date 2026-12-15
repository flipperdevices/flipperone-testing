"""Bounded execution of test-owned, standalone Python helpers on the DUT."""
import json
import re
import time
import uuid
from pathlib import Path

from fone_testing.infrastructure.transports.commands import json_reply
from fone_testing.runtime.component import Component
from fone_testing.runtime.errors import Failure


class LinuxHelper(Component):
    def run(self, source: Path, request: dict, *, label: str, seconds: int, timeout: int,
            reserve: int, mount_namespace: bool = False, kill_after: int = 75,
            support_files: tuple[Path, ...] = (), arguments: tuple[str, ...] = ()) -> dict:
        """Return the helper's reply and exit code; the caller owns its verdict."""
        ctx = self.resources
        if ctx.remaining(reserve) < reserve:
            raise Failure(f'{label} needs {reserve} seconds remaining in the run budget')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}', label):
            raise ValueError('Helper label must be a short filename-safe identifier')
        sources = (source, *support_files)
        if len({path.name for path in sources}) != len(sources):
            raise ValueError('Helper files must have distinct filenames')
        run_id = label + '-' + uuid.uuid4().hex
        directory = ctx.remote + '/' + run_id
        remote = directory + '/' + source.name
        pending = None
        created = False
        try:
            with self.step('Upload the test helper: ' + label):
                ctx.shell.run(['mkdir', '-p', '--', ctx.remote], run_id + '-parent', timeout=10)
                ctx.shell.run(['mkdir', '-m', '700', '--', directory], run_id + '-directory', timeout=10)
                created = True
                for path in sources:
                    ctx.shell.upload(directory + '/' + path.name, path.read_bytes(), run_id + '-upload-' + path.name)
            argv = ['sudo', '-n']
            if mount_namespace:
                argv += ['unshare', '--mount', '--propagation', 'private']
            argv += ['timeout', '--kill-after=' + str(kill_after), str(seconds), 'python3', '-B', remote, *arguments]
            with self.step('Execute the test helper: ' + label):
                started = time.time()
                response = ctx.shell.run(argv, run_id, input=json.dumps(request).encode(),
                                         timeout=timeout, check=False)
                finished = time.time()
                result = json_reply(response.stdout, run_id)
                result['exit_code'] = response.returncode
                result['host_timing'] = {'started_at': started, 'finished_at': finished}
                self.attach('Test helper reply: ' + label, result)
                return result
        except BaseException as error:
            pending = error
            raise
        finally:
            try:
                if created:
                    with self.step('Remove the test helper: ' + label):
                        ctx.shell.run(['sudo', '-n', 'rm', '-rf', '--', directory],
                                      run_id + '-remove-helper', timeout=10, purpose='cleanup')
            except Exception as error:
                if pending is None:
                    raise
                pending.add_note('Helper cleanup also failed: ' + str(error))
