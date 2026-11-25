"""The launch guard run by a real ``sh`` and ``sha256sum`` against a DUT-like remote directory.

The guard checks the bundle the DUT holds against this host's files before the
launcher starts: tools/SHA256SUMS and dut_runner.py against the host digests, then
every bundle file against that list, and nothing in bin/ that the list does not name.
Anything else ends with exit 95 and runs nothing. In a launch the check runs after the
scenario guard's exec, so its code differs from the guard's 97.
Paths contain spaces so that a missing quote of a positional parameter shows. The DUT's
``sh`` is dash (Debian); where dash is installed the guard also runs under it.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from fone_testing.platforms.linux.tools import bundle_guard
from fone_testing.runtime.paths import AGENTS_ROOT
from tests.framework.fakes.workload_bundle import fake_bundle

PLAN = b'{"commands": "the plan the launcher reads on stdin"}\n'
# Stands in for `env PATH=... python3 dut_runner.py launch <stage>`: echoes its stdin,
# marks that it ran and exits with a code of its own.
COMMAND = '#!/bin/sh\ncat\n: > "$1"\nexit 7\n'


def remote_layout(tmp_path):
    """A host bundle, and the remote directory as the DUT has it after delivery."""
    host = tmp_path / 'host bundle' / 'tools'
    host.parent.mkdir()
    fake_bundle(host)
    remote = tmp_path / 'var tmp' / 'fone-nightly run'
    remote.mkdir(parents=True)
    shutil.copytree(host, remote / 'tools', symlinks=True)
    shutil.copyfile(AGENTS_ROOT / 'workloads.py', remote / 'dut_runner.py')
    context = SimpleNamespace(remote=str(remote), args=SimpleNamespace(tools_dir=str(host)))
    return context, remote


def change_tool_file(remote):
    path = remote / 'tools/libexec/stress-ng'
    path.write_bytes(path.read_bytes() + b'changed')


def change_checksum_list(remote):
    # A list that still describes the DUT's files, but is not the host's list.
    path = remote / 'tools/SHA256SUMS'
    lines = path.read_text().splitlines()
    path.write_text('\n'.join(reversed(lines)) + '\n')


def remove_runner(remote):
    (remote / 'dut_runner.py').unlink()


def stale_runner(remote):
    (remote / 'dut_runner.py').write_text('# the runner of an earlier delivery\n')


def remove_remote(remote):
    shutil.rmtree(remote)


def unlisted_entry(name, *, link=False):
    """An extra entry in the DUT bundle's bin/, which comes first on the launcher's PATH."""
    def add(remote):
        path = remote / 'tools/bin' / name
        if link:
            path.symlink_to('/bin/sh')
        else:
            path.write_text('#!/bin/sh\necho "this ran as root"\n')
            path.chmod(0o755)
    return add


# The guard's own argv names `sh`; the same text also runs under dash where it exists.
SHELLS = ['sh', *(['dash'] if shutil.which('dash') else [])]
STALE = {'changed-tool-file': change_tool_file, 'changed-SHA256SUMS': change_checksum_list,
         'missing-runner': remove_runner, 'stale-runner': stale_runner, 'absent-remote': remove_remote,
         'unlisted-bin-python3': unlisted_entry('python3'), 'unlisted-hidden-bin-entry': unlisted_entry('.python3'),
         'unlisted-dot-dot-bin-entry': unlisted_entry('..python3'),
         'unlisted-bin-link': unlisted_entry('env', link=True)}


def run_guard(argv, shell):
    assert argv[0] == 'sh'
    return subprocess.run([shell, *argv[1:]], input=PLAN, capture_output=True, timeout=60,
                          env={'PATH': os.environ.get('PATH', os.defpath)})


@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('case', ['fresh', *STALE])
def test_guard_execs_the_command_only_for_the_host_bundle(tmp_path, case, shell):
    context, remote = remote_layout(tmp_path)
    command = tmp_path / 'tool dir' / 'launch stage'
    command.parent.mkdir()
    command.write_text(COMMAND)
    command.chmod(0o755)
    marker = tmp_path / 'tool dir' / 'it ran'
    if case != 'fresh':
        STALE[case](remote)
    proc = run_guard([*bundle_guard(context, launch=True), str(command), str(marker)], shell)
    if case == 'fresh':
        # The launcher gets the plan the host sent on the same stdin.
        assert (proc.returncode, proc.stdout) == (7, PLAN), proc.stderr
        assert marker.exists()
    else:
        assert proc.returncode == 95, proc.stderr
        assert proc.stdout == b''
        assert not marker.exists()


@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('case', ['fresh', *STALE])
def test_check_only_guard_returns_0_or_95(tmp_path, case, shell):
    context, remote = remote_layout(tmp_path)
    if case != 'fresh':
        STALE[case](remote)
    marker = tmp_path / 'not run'
    # Arguments after the three parameters are never run by the check.
    proc = run_guard([*bundle_guard(context, launch=False), 'touch', str(marker)], shell)
    assert proc.returncode == (0 if case == 'fresh' else 95), proc.stderr
    assert proc.stdout == b''
    assert not marker.exists()


def test_the_guard_text_carries_no_value(tmp_path):
    # Every value is a positional parameter: the script is the same for every run.
    context, remote = remote_layout(tmp_path)
    argv = bundle_guard(context, launch=True)
    assert argv[:2] == ['sh', '-c'] and argv[3:5] == ['fone-bundle-check', str(remote)]
    assert str(remote) not in argv[2] and argv[5] not in argv[2] and argv[6] not in argv[2]
    assert argv[2] == bundle_guard(SimpleNamespace(remote='/var/tmp/other', args=context.args), launch=True)[2]


@pytest.mark.parametrize('shell', SHELLS)
def test_the_bundle_check_leaves_the_plan_on_stdin(tmp_path, shell):
    # sha256sum hashes its stdin for a list entry named "-" (GNU, the DUT's, and macOS, which
    # also wants a file of that name to exist); the check must not take the launcher's plan.
    # The entry expects the empty stream a check that reads no stdin sees.
    context, remote = remote_layout(tmp_path)
    entry = hashlib.sha256(b'').hexdigest() + '  -\n'
    for tools in (Path(context.args.tools_dir), remote / 'tools'):
        (tools / '-').write_bytes(b'')
        (tools / 'SHA256SUMS').write_text((tools / 'SHA256SUMS').read_text() + entry)
    command = tmp_path / 'launch stage'
    command.write_text(COMMAND)
    command.chmod(0o755)
    proc = run_guard([*bundle_guard(context, launch=True), str(command), str(tmp_path / 'ran')], shell)
    assert (proc.returncode, proc.stdout) == (7, PLAN), proc.stderr
