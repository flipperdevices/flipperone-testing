"""Read regular evidence files without following links or accepting replacement."""
import errno
import os
from pathlib import Path
import stat
import tempfile


def is_link(path):
    try:
        info = Path(path).lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def open_readonly(path):
    """Return a descriptor; verify file identity before the caller reads bytes.

    Windows has no O_NOFOLLOW. lstat/fstat identity checks also reject a file
    replaced between validation and open, while reparse points are refused.
    """
    before = Path(path).lstat()
    if is_link(path) or not stat.S_ISREG(before.st_mode):
        raise OSError(errno.ELOOP, 'Evidence must be a regular file without links', str(path))
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode)
                or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)):
            raise OSError(errno.ESTALE, 'Evidence changed while opening', str(path))
        if not hasattr(os, 'O_NOFOLLOW') and not before.st_ino:
            raise OSError(errno.ENOTSUP, 'Evidence file identity is unavailable', str(path))
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def write_atomic(path, text):
    """Replace a text file in one step; a reader never sees a partial body."""
    path = Path(path)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(text)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
