"""The launch guard run by a real ``sh`` and ``sha256sum`` against a DUT-like remote directory.

The guard checks the bundle the DUT holds against this host's files before the
scenario starts: tools/SHA256SUMS against the host digest, then every bundle file
against that list, and nothing in bin/ that the list does not name.
Anything else ends with exit 95 and runs nothing. In a launch the check runs after the
scenario guard's exec, so its code differs from the guard's 97; the nested chain the host
builds for a launch is run as a whole too.
Paths contain spaces so that a missing quote of a positional parameter shows. The DUT's
``sh`` is dash (Debian); where dash is installed the guard also runs under it. The
``sha256sum`` first on PATH reports a missing file on stdout, as uutils (Ubuntu 26.04) does.
"""
import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
from types import SimpleNamespace

import pytest

from fone_testing.platforms.linux.scenarios import Scenarios, closure
from fone_testing.platforms.linux.tools import LAUNCH_GUARD, bundle_guard
from tests.framework.fakes.loud_sha256sum import loud_sha256sum_path
from tests.framework.fakes.workload_bundle import fake_bundle

PLAN = b'{"commands": "the plan the launcher reads on stdin"}\n'
# Stands in for `env PATH=... /usr/bin/python3 launcher.py launch <stage>`: echoes its stdin,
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
    context = SimpleNamespace(remote=str(remote), args=SimpleNamespace(tools_dir=str(host)))
    return context, remote


def change_tool_file(remote):
    path = remote / 'tools/libexec/stress-ng'
    path.write_bytes(path.read_bytes() + b'changed')


def remove_tool_file(remote):
    (remote / 'tools/libexec/stress-ng').unlink()


def change_checksum_list(remote):
    # A list that still describes the DUT's files, but is not the host's list.
    path = remote / 'tools/SHA256SUMS'
    lines = path.read_text().splitlines()
    path.write_text('\n'.join(reversed(lines)) + '\n')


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
STALE = {'changed-tool-file': change_tool_file, 'missing-tool-file': remove_tool_file,
         'changed-SHA256SUMS': change_checksum_list, 'absent-remote': remove_remote,
         'unlisted-bin-python3': unlisted_entry('python3'), 'unlisted-hidden-bin-entry': unlisted_entry('.python3'),
         'unlisted-dot-dot-bin-entry': unlisted_entry('..python3'),
         'unlisted-bin-link': unlisted_entry('env', link=True)}


@pytest.fixture(autouse=True)
def loud_sha256sum(tmp_path, monkeypatch):
    # A refusal prints nothing on stdout although uutils sha256sum reports a missing file there.
    monkeypatch.setenv('PATH', loud_sha256sum_path(tmp_path / 'loud sha256sum'))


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
    # Arguments after the two parameters are never run by the check.
    proc = run_guard([*bundle_guard(context, launch=False), 'touch', str(marker)], shell)
    assert proc.returncode == (0 if case == 'fresh' else 95), proc.stderr
    assert proc.stdout == b''
    assert not marker.exists()
    if case == 'missing-tool-file':
        # Silent on stdout, the refusal still names the missing file in the command log.
        assert b'libexec/stress-ng' in proc.stderr


def test_the_guard_text_carries_no_value(tmp_path):
    # Every value is a positional parameter: the script is the same for every run.
    context, remote = remote_layout(tmp_path)
    argv = bundle_guard(context, launch=True)
    # $1 the remote, $2 the digest of the host's tools/SHA256SUMS; `shift 2` leaves the launch.
    assert argv[:2] == ['sh', '-c'] and argv[3:] == ['fone-bundle-check', str(remote),
                                                     hashlib.sha256(Path(context.args.tools_dir, 'SHA256SUMS')
                                                                    .read_bytes()).hexdigest()]
    assert str(remote) not in argv[2] and argv[5] not in argv[2]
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


# Stands in for `env PATH=... /usr/bin/python3 launcher.py launch <stage>` after both guards:
# its pid, then the plan it read on stdin, then an exit code of its own.
NESTED_COMMAND = '#!/bin/sh\necho "$$"\ncat\nexit 7\n'


def nested_launch(tmp_path, shell, *, stale_files=False, stale_bundle=None):
    """The argv ``Scenarios.command`` builds for a launch, run by ``shell`` with a stand-in for the interpreter.

    The scenario files are placed after the bundle change, as the delivery after a 97 does,
    so an absent remote is one that holds only the scenario files.
    """
    context, remote = remote_layout(tmp_path)
    if stale_bundle is not None:
        STALE[stale_bundle](remote)
    directory = remote / 'scenarios'
    directory.mkdir(parents=True)
    for path in closure('launcher'):
        shutil.copyfile(path, directory / path.name)
    if stale_files:
        with (directory / 'launcher.py').open('a') as stream:
            stream.write('# the launcher of an earlier delivery\n')
    command = tmp_path / 'tool dir' / 'python3 stand-in'
    command.parent.mkdir()
    command.write_text(NESTED_COMMAND)
    command.chmod(0o755)
    argv = Scenarios(context).command('launcher', 'launch', args=('cpu',), tools_path=True, shown=['x'])[0]
    assert argv[:2] == ['sudo', '-n']
    argv = argv[2:]
    bundle = argv.index(LAUNCH_GUARD) - 2
    assert argv[bundle:bundle + 2] == ['sh', '-c']
    # Both links run under the shell of the test; everything from env on is the stand-in.
    argv[bundle] = shell
    return [*argv[:argv.index('env')], str(command)]


def run_nested(argv, shell):
    """``run_guard`` in a session of its own, so whatever the chain started is killed with its group."""
    assert argv[0] == 'sh'
    proc = subprocess.Popen([shell, *argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True,
                            env={'PATH': os.environ.get('PATH', os.defpath)})
    try:
        stdout, stderr = proc.communicate(PLAN, timeout=60)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr), proc.pid


@pytest.mark.parametrize('shell', SHELLS)
def test_nested_guards_refuse_stale_scenario_files_before_the_bundle(tmp_path, shell):
    # The delivery check answers first: the host delivers the scenario files, and only the
    # second run can tell it that the bundle is stale too.
    proc, _ = run_nested(nested_launch(tmp_path, shell, stale_files=True, stale_bundle='changed-tool-file'), shell)
    assert (proc.returncode, proc.stdout) == (97, b''), proc.stderr


@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('case', STALE)
def test_nested_guards_refuse_a_stale_bundle_with_95(tmp_path, case, shell):
    proc, _ = run_nested(nested_launch(tmp_path, shell, stale_bundle=case), shell)
    assert (proc.returncode, proc.stdout) == (95, b''), proc.stderr


@pytest.mark.parametrize('shell', SHELLS)
def test_nested_guards_exec_the_launch_as_one_process(tmp_path, shell):
    # Every link is an exec: the process the host started is the one that runs the launch,
    # so python3 stays sudo's direct child and gets the plan on the same stdin.
    proc, pid = run_nested(nested_launch(tmp_path, shell), shell)
    assert proc.returncode == 7, proc.stderr
    assert proc.stdout == f'{pid}\n'.encode() + PLAN
