"""Own the local process group for the entire lifetime of a command."""
import os
import signal
import subprocess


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


def run(argv, *, input=None, timeout, **kwargs):
    if input is not None:
        kwargs['stdin'] = subprocess.PIPE
    with spawn(argv, **kwargs) as process:
        try:
            stdout, stderr = process.communicate(input, timeout=timeout)
            return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired as expired:
            stop(process)
            stdout, stderr = process.communicate(timeout=5)
            expired.output, expired.stderr = stdout, stderr
            raise
        finally:
            stop(process)
