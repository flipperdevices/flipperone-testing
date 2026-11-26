"""The scenario guard and the atomic upload run by a real ``sh`` against a DUT-like directory.

The guard starts a scenario only when every file of its closure in the DUT's scenario
directory matches the host's digest and is a regular file in a directory that is not a
link; anything else ends with exit 97 and runs nothing. ``Ssh.upload`` writes a temporary
file beside the target, checks it and renames it over the target. Paths contain spaces so
that a missing quote of a positional parameter shows. The DUT's ``sh`` is dash (Debian);
where dash is installed both scripts also run under it. The ``sha256sum`` first on PATH
reports a missing file on stdout, as uutils (Ubuntu 26.04) does.
"""
import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess

import pytest

from fone_testing.infrastructure.transports.commands import UPLOAD
from fone_testing.platforms.linux.scenarios import OUTPUT_WRAPPER, RESULT_READ, SCENARIO_GUARD, closure, scenario_file
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.loud_sha256sum import loud_sha256sum_path
from tests.framework.fakes.local_dut import local_context

# user_update brings two declared siblings, so a missing or stale sibling can be arranged.
SCENARIO = 'user_update'
REQUEST = b'{"token": "the request the scenario reads on stdin"}\n'
# Stands in for `python3 -B <dir>/<name>.py <action>`: copies its stdin to the marker file
# given as its argument, which also shows that it ran, and exits with a code of its own.
COMMAND = '#!/bin/sh\ncat > "$1"\nexit 7\n'

# The guard's own argv names `sh`; the same text also runs under dash where it exists.
SHELLS = ['sh', *(['dash'] if shutil.which('dash') else [])]


@pytest.fixture(autouse=True)
def loud_sha256sum(tmp_path, monkeypatch):
    # A refusal prints nothing on stdout although uutils sha256sum reports a missing file there.
    monkeypatch.setenv('PATH', loud_sha256sum_path(tmp_path / 'loud sha256sum'))


def check_list(files):
    """The check list the runner sends: sha256sum lines naming each file by its bare name."""
    return ''.join(hashlib.sha256(Path(path).read_bytes()).hexdigest() + '  ' + Path(path).name + '\n'
                   for path in files)


def dut_directory(tmp_path):
    """The DUT's scenario directory after a delivery of the closure; its path contains spaces."""
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    directory.mkdir(parents=True)
    for path in closure(SCENARIO):
        shutil.copyfile(path, directory / path.name)
    return directory


def launch(tmp_path):
    """The stand-in launch and the marker it writes."""
    command = tmp_path / 'tool dir' / 'launch scenario'
    command.parent.mkdir()
    command.write_text(COMMAND)
    command.chmod(0o755)
    return command, tmp_path / 'tool dir' / 'it ran'


def run_guard(shell, directory, command, marker, request=REQUEST, request_path='', timeout=60):
    argv = [shell, '-c', SCENARIO_GUARD, 'fone-scenario-check', str(directory), check_list(closure(SCENARIO)),
            str(request_path), str(command), str(marker)]
    # Its own process group, as in run_output: a guard blocked opening a FIFO has forked
    # first, so a timeout that kills only the shell would leave that child behind.
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={'PATH': os.environ.get('PATH', os.defpath)}, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(request, timeout=timeout)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def assert_refused(proc, marker):
    assert proc.returncode == 97, proc.stderr
    assert proc.stdout == b''
    assert not marker.exists()


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_runs_the_launch_when_every_file_matches(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    proc = run_guard(shell, directory, command, marker)
    # The launch's own exit code is the guard's; the request reached it unchanged.
    assert (proc.returncode, proc.stdout) == (7, b''), proc.stderr
    assert marker.read_bytes() == REQUEST


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_a_tampered_file_with_97(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    path = directory / 'profiles.py'
    path.write_bytes(path.read_bytes() + b'\n# changed on the DUT\n')
    assert_refused(run_guard(shell, directory, command, marker), marker)


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_a_missing_sibling_with_97(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    (directory / '_profile_volume.py').unlink()
    proc = run_guard(shell, directory, command, marker)
    assert_refused(proc, marker)
    # Silent on stdout, the refusal still names the missing file in the command log.
    assert b'_profile_volume.py' in proc.stderr


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_a_symlinked_file_with_97(tmp_path, shell):
    # The link resolves to a file with the right digest: only the link itself is wrong.
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    elsewhere = tmp_path / 'other dir' / 'profiles.py'
    elsewhere.parent.mkdir()
    (directory / 'profiles.py').rename(elsewhere)
    (directory / 'profiles.py').symlink_to(elsewhere)
    assert_refused(run_guard(shell, directory, command, marker), marker)


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_a_symlinked_scenarios_directory_with_97(tmp_path, shell):
    # Every file behind the link matches: only the directory being a link is wrong.
    real = dut_directory(tmp_path)
    directory = real.with_name('linked scenarios')
    directory.symlink_to(real, target_is_directory=True)
    command, marker = launch(tmp_path)
    assert_refused(run_guard(shell, directory, command, marker), marker)


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_a_missing_directory_with_97(tmp_path, shell):
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    command, marker = launch(tmp_path)
    assert_refused(run_guard(shell, directory, command, marker), marker)


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_handles_paths_with_spaces(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    assert ' ' in str(directory) and ' ' in str(command) and ' ' in str(marker)
    assert run_guard(shell, directory, command, marker).returncode == 7
    marker.unlink()
    path = directory / 'user_update.py'
    path.write_bytes(b'# a stale delivery\n')
    assert_refused(run_guard(shell, directory, command, marker), marker)


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_leaves_stdin_to_the_scenario(tmp_path, shell):
    # With no request file the checks read nothing of stdin: a request larger than a pipe
    # buffer reaches the scenario whole.
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    request = b'{"blob": "' + b'x' * 300_000 + b'"}\n'
    assert run_guard(shell, directory, command, marker, request).returncode == 7
    assert marker.read_bytes() == request


UNIT_REQUEST = 'fone-user-update-' + 'a' * 32 + '-' + 'b' * 32 + '.service.json'


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_writes_the_request_file_owner_only_and_hands_no_stdin_to_the_launch(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    request_path = directory / UNIT_REQUEST
    proc = run_guard(shell, directory, command, marker, request_path=request_path)
    assert proc.returncode == 7, proc.stderr
    assert request_path.read_bytes() == REQUEST
    assert stat.S_IMODE(request_path.stat().st_mode) == 0o600
    # The request went into the file; the launch ran and found its stdin at the end.
    assert marker.read_bytes() == b''


def plant(kind, path, tmp_path):
    """Something already at the request path; returns a check that it was left as it was."""
    outside = tmp_path / 'outside file'
    if kind == 'file':
        path.write_bytes(b'planted\n')
        return lambda: path.read_bytes() == b'planted\n'
    if kind == 'symlink to a file':
        outside.write_bytes(b'not to be written\n')
        path.symlink_to(outside)
        return lambda: outside.read_bytes() == b'not to be written\n'
    if kind == 'dangling symlink':
        path.symlink_to(outside)
        return lambda: not outside.exists() and path.is_symlink()
    fifo = tmp_path / 'a fifo'
    os.mkfifo(fifo)
    path.symlink_to(fifo)
    return lambda: stat.S_ISFIFO(fifo.stat().st_mode)


@pytest.mark.parametrize('kind', ['file', 'symlink to a file', 'dangling symlink', 'symlink to a FIFO'])
@pytest.mark.parametrize('shell', SHELLS)
def test_guard_refuses_an_existing_request_path_with_96(tmp_path, shell, kind):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    request_path = directory / UNIT_REQUEST
    unchanged = plant(kind, request_path, tmp_path)
    # Opening the FIFO for writing would block without a reader: the timeout shows it was opened.
    proc = run_guard(shell, directory, command, marker, request_path=request_path, timeout=10)
    assert proc.returncode == 96, proc.stderr
    assert proc.stdout == b''
    assert not marker.exists()
    assert unchanged()


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_answers_96_when_the_request_file_cannot_be_written(tmp_path, shell):
    # No such path to create the file at stands in for a full or failing file system: the
    # same 96 as an existing path, which is why the host's message names both.
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    request_path = directory / 'no such directory' / UNIT_REQUEST
    proc = run_guard(shell, directory, command, marker, request_path=request_path, timeout=10)
    assert proc.returncode == 96, proc.stderr
    assert proc.stdout == b''
    assert not marker.exists() and not request_path.parent.exists()


@pytest.mark.parametrize('shell', SHELLS)
def test_guard_writes_no_request_file_when_a_check_fails(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    path = directory / 'profiles.py'
    path.write_bytes(path.read_bytes() + b'\n# changed on the DUT\n')
    request_path = directory / UNIT_REQUEST
    assert_refused(run_guard(shell, directory, command, marker, request_path=request_path), marker)
    assert not request_path.exists() and not request_path.is_symlink()


# Stands in for a background scenario: its stdout is the request it read, then a line of its own.
PRINTER = '#!/bin/sh\ncat\necho "{\\"status\\": \\"passed\\"}"\nexit 3\n'


def run_output(shell, result_path, directory, command, marker=None, timeout=60):
    """The wrapper around the guarded launch, as Scenarios.start builds it; ``marker`` is the launch's argument."""
    argv = [shell, '-c', OUTPUT_WRAPPER, 'fone-scenario-output', str(result_path),
            shell, '-c', SCENARIO_GUARD, 'fone-scenario-check', str(directory), check_list(closure(SCENARIO)), '',
            str(command), *([str(marker)] if marker else [])]
    # Its own process group: a shell blocked opening a FIFO forks first, so killing only the
    # wrapper would leave that child behind.
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={'PATH': os.environ.get('PATH', os.defpath)}, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(REQUEST, timeout=timeout)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def printer(tmp_path):
    command = tmp_path / 'tool dir' / 'print scenario'
    command.parent.mkdir(exist_ok=True)
    command.write_text(PRINTER)
    command.chmod(0o755)
    return command


@pytest.mark.parametrize('shell', SHELLS)
def test_output_wrapper_puts_the_launch_stdout_into_the_result_file(tmp_path, shell):
    directory = dut_directory(tmp_path)
    result_path = directory / 'net-listener.1.out'
    proc = run_output(shell, result_path, directory, printer(tmp_path))
    # The launch's status is passed through, its stdout is in the file and nowhere else.
    assert (proc.returncode, proc.stdout) == (3, b''), proc.stderr
    assert result_path.read_bytes() == REQUEST + b'{"status": "passed"}\n'
    # The final read prints it and removes it in the same call.
    read = subprocess.run([shell, '-c', RESULT_READ, 'fone-scenario-result', str(result_path)],
                          capture_output=True, timeout=60)
    assert (read.returncode, read.stdout) == (0, REQUEST + b'{"status": "passed"}\n')
    assert not result_path.exists()


@pytest.mark.parametrize('kind', ['file', 'symlink to a file', 'dangling symlink', 'symlink to a FIFO'])
@pytest.mark.parametrize('shell', SHELLS)
def test_output_wrapper_refuses_an_existing_result_path(tmp_path, shell, kind):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    result_path = directory / 'net-listener.1.out'
    unchanged = plant(kind, result_path, tmp_path)
    # Writing into the FIFO would block without a reader: the timeout shows it was opened.
    proc = run_output(shell, result_path, directory, command, marker, timeout=10)
    assert proc.returncode == 96, proc.stderr
    assert proc.stdout == b''
    assert not marker.exists()
    assert unchanged()


@pytest.mark.parametrize('shell', SHELLS)
def test_output_wrapper_leaves_no_result_file_when_the_guard_refuses(tmp_path, shell):
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    path = directory / 'profiles.py'
    path.write_bytes(path.read_bytes() + b'\n# changed on the DUT\n')
    result_path = directory / 'net-listener.1.out'
    assert_refused(run_output(shell, result_path, directory, command, marker), marker)
    assert not result_path.exists() and not result_path.is_symlink()


@pytest.mark.parametrize('shell', SHELLS)
def test_output_wrapper_leaves_no_result_file_when_a_sibling_is_missing(tmp_path, shell):
    # uutils sha256sum names the missing file on stdout, here the result file: it would stay
    # behind, not empty, after the 97.
    directory = dut_directory(tmp_path)
    command, marker = launch(tmp_path)
    (directory / '_profile_volume.py').unlink()
    result_path = directory / 'net-listener.1.out'
    assert_refused(run_output(shell, result_path, directory, command, marker), marker)
    assert not result_path.exists() and not result_path.is_symlink()


@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('linked', [False, True])
def test_output_wrapper_answers_97_for_an_absent_or_linked_directory(tmp_path, shell, linked):
    # The first start in a root: nothing is created, the delivery makes the directory.
    command, marker = launch(tmp_path)
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    if linked:
        real = dut_directory(tmp_path / 'real')
        directory.parent.mkdir(parents=True)
        directory.symlink_to(real, target_is_directory=True)
    assert_refused(run_output(shell, directory / 'net-listener.1.out', directory, command, marker), marker)
    assert not (directory / 'net-listener.1.out').exists()
    if linked:
        assert sorted(path.name for path in real.iterdir()) == sorted(path.name for path in closure(SCENARIO))


def upload_context(tmp_path, shell):
    """A local DUT whose ``sh`` is ``shell``: the hop and the upload script both resolve it on PATH."""
    shims = tmp_path / 'shell shim'
    shims.mkdir()
    (shims / 'sh').symlink_to(shutil.which(shell))
    ctx = local_context(tmp_path / 'output', tmp_path / 'var tmp' / 'fone run', shims)
    ctx.output.mkdir(parents=True, exist_ok=True)
    return ctx


def listing(directory):
    return sorted(path.name for path in directory.iterdir())


@pytest.mark.parametrize('shell', SHELLS)
def test_upload_is_atomic_and_verified(tmp_path, shell):
    ctx = upload_context(tmp_path, shell)
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    target = directory / 'profiles.py'
    contents = scenario_file('profiles').read_bytes()
    ctx.shell.upload(str(target), b'the earlier delivery\n', 'upload-check')
    # Created private: a 0700 directory and a 0600 file.
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    earlier = tmp_path / 'earlier link'
    os.link(target, earlier)

    ctx.shell.upload(str(target), contents, 'upload-check')
    assert target.read_bytes() == contents
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    # A rename over the target, not a write into it: the earlier file is untouched, and
    # no temporary file is left beside the target.
    assert earlier.read_bytes() == b'the earlier delivery\n'
    assert listing(directory) == ['profiles.py']


@pytest.mark.parametrize('shell', SHELLS)
def test_upload_refuses_a_symlinked_directory(tmp_path, shell):
    ctx = upload_context(tmp_path, shell)
    real = tmp_path / 'real dir'
    real.mkdir()
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    directory.parent.mkdir(parents=True)
    directory.symlink_to(real, target_is_directory=True)
    with pytest.raises(Failure, match='upload-check: exit 1: .*is not a plain directory'):
        ctx.shell.upload(str(directory / 'profiles.py'), b'payload\n', 'upload-check')
    assert listing(real) == []


@pytest.mark.parametrize('shell', SHELLS)
def test_upload_refuses_a_directory_at_the_target(tmp_path, shell):
    # mv would move the file into the directory instead of replacing it.
    ctx = upload_context(tmp_path, shell)
    target = tmp_path / 'var tmp' / 'fone run' / 'scenarios' / 'profiles.py'
    target.mkdir(parents=True)
    with pytest.raises(Failure, match='upload-check: exit 1: .*profiles.py is a directory'):
        ctx.shell.upload(str(target), b'payload\n', 'upload-check')
    assert listing(target) == []
    assert listing(target.parent) == ['profiles.py']


@pytest.mark.parametrize('shell', SHELLS)
def test_upload_replaces_a_symlinked_file_instead_of_writing_through_it(tmp_path, shell):
    ctx = upload_context(tmp_path, shell)
    outside = tmp_path / 'outside file'
    outside.write_bytes(b'not to be written\n')
    target = tmp_path / 'var tmp' / 'fone run' / 'scenarios' / 'profiles.py'
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    ctx.shell.upload(str(target), b'payload\n', 'upload-check')
    assert not target.is_symlink()
    assert target.read_bytes() == b'payload\n'
    assert outside.read_bytes() == b'not to be written\n'
    assert listing(target.parent) == ['profiles.py']


@pytest.mark.parametrize('shell', SHELLS)
def test_upload_leaves_no_temporary_file_after_a_digest_mismatch(tmp_path, shell):
    # The digest is not that of what stdin carries (a transfer cut short, say).
    directory = tmp_path / 'var tmp' / 'fone run' / 'scenarios'
    directory.mkdir(parents=True)
    (directory / 'profiles.py').write_bytes(b'the earlier delivery\n')
    argv = [shell, '-c', UPLOAD, 'fone-upload', str(directory), 'profiles.py', hashlib.sha256(b'other').hexdigest()]
    proc = subprocess.run(argv, input=b'payload\n', capture_output=True, timeout=60,
                          env={'PATH': os.environ.get('PATH', os.defpath)})
    assert proc.returncode == 1
    assert b'was not written intact' in proc.stderr
    assert listing(directory) == ['profiles.py']
    assert (directory / 'profiles.py').read_bytes() == b'the earlier delivery\n'
