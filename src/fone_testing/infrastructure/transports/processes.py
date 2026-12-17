"""Own the local process group for the entire lifetime of a command."""
import os
import signal
import subprocess
import time
import tempfile


def spawn(argv, **kwargs):
    return subprocess.Popen(argv, start_new_session=os.name == 'posix', **kwargs)


def alive(process):
    status = process.poll()  # Reap the leader before checking its descendants.
    if os.name != 'posix':
        return status is None
    try:
        os.killpg(process.pid, 0)
        return True
    except ProcessLookupError:
        return False


def stop(process):
    def send(kill=False):
        try:
            if os.name == 'posix':
                os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)
            elif process.poll() is None:
                (process.kill if kill else process.terminate)()
        except ProcessLookupError:
            pass
    send()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        send(kill=True)
        process.wait(timeout=5)
    finally:
        if os.name == 'posix':
            send(kill=True)  # The leader can exit while a descendant still runs.


def _communicate(process, input, timeout, check_wait):
    if check_wait is None:
        return process.communicate(input, timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = process.communicate(input, timeout=min(1, max(0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired as expired:
            check_wait(expired.stdout)
            if time.monotonic() >= deadline:
                expired.timeout = timeout
                raise
        else:
            check_wait(stdout)
            return stdout, stderr


def run(argv, *, input=None, timeout, check_wait=None, **kwargs):
    if check_wait is not None:
        check_wait()
        if input is not None:
            # communicate(None) after a timeout cannot resume a partially
            # written stdin pipe. Give ssh a private, seekable input instead.
            with tempfile.TemporaryFile() as stream:
                stream.write(input)
                stream.seek(0)
                return _run(argv, None, timeout, check_wait, stdin=stream, **kwargs)
    if input is not None:
        kwargs['stdin'] = subprocess.PIPE
    return _run(argv, input, timeout, check_wait, **kwargs)


def _run(argv, input, timeout, check_wait, **kwargs):
    with spawn(argv, **kwargs) as process:
        try:
            stdout, stderr = _communicate(process, input, timeout, check_wait)
            return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired as expired:
            stop(process)
            stdout, stderr = process.communicate(timeout=5)
            expired.output, expired.stderr = stdout, stderr
            raise
        finally:
            stop(process)
