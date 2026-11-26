"""A ``sha256sum`` that reports a missing file on stdout, as uutils coreutils does even under ``--status``.

The uutils ``sha256sum --check --status`` (Ubuntu 26.04, the CI runner's) still prints
``<name>: FAILED open or read`` on stdout for a listed file it cannot open; GNU coreutils
(Debian, the DUT's) and macOS print nothing there. The fake writes that line and leaves the
check itself to the real ``sha256sum``, so a guard that lets the line reach its stdout
fails on every host.
"""
import os
import shutil
import sys

SCRIPT = '''#!{python}
import os
import subprocess
import sys

args = sys.argv[1:]
stdin = None
if '--check' in args or '-c' in args:
    # The check list is the last argument; "-" reads it from stdin, which the real one then gets.
    try:
        if args[-1] == '-':
            listing = stdin = sys.stdin.buffer.read()
        else:
            with open(args[-1], 'rb') as stream:
                listing = stream.read()
    except OSError:
        listing = b''
    for line in listing.splitlines():
        # 64 hex digits, two characters, then the name from column 67.
        name = line[66:]
        if name and name != b'-' and not os.path.exists(name):
            sys.stdout.buffer.write(name + b': FAILED open or read\\n')
    sys.stdout.flush()
sys.exit(subprocess.run([{real!r}, *args], input=stdin).returncode)
'''


def loud_sha256sum_path(directory):
    """``PATH`` with the fake first; ``directory`` (created here) holds it, the real one is found on today's ``PATH``."""
    path = os.environ.get('PATH', os.defpath)
    real = shutil.which('sha256sum', path=path)
    assert real, 'no sha256sum on PATH'
    directory.mkdir(parents=True)
    fake = directory / 'sha256sum'
    fake.write_text(SCRIPT.format(python=sys.executable, real=real))
    fake.chmod(0o755)
    return str(directory) + os.pathsep + path
