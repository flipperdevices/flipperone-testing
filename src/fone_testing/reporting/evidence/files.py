"""Bounded evidence files and structured JSON at the publication boundary."""
import errno
import json
import os
from pathlib import Path
import stat
import tempfile

from . import strict_json

MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_FILES = 16_384


class SanitizationError(ValueError):
    pass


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


def safe_attachment_path(path, *, root=None, limit=MAX_FILE):
    """Return a bounded regular file; refuse symlinks, including ancestors."""
    path = Path(path).absolute()
    if any(is_link(p) for p in (path, *path.parents)):
        raise SanitizationError('Symlink evidence is not permitted')
    if root is not None and path.parent != Path(root).absolute():
        raise SanitizationError('Attachment must be a direct child of the results directory')
    if not path.is_file() or not 0 <= path.stat().st_size <= limit:
        raise SanitizationError('Evidence must be a bounded regular file')
    return path


def read_file(path, *, root=None, limit=MAX_FILE):
    path = safe_attachment_path(path, root=root, limit=limit)
    with os.fdopen(open_readonly(path), 'rb') as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise SanitizationError('Evidence exceeds its size limit')
    return body


def parse_json(body):
    try:
        return strict_json.loads(body)
    except ValueError:
        raise SanitizationError('Invalid JSON evidence') from None


def read_json(path, *, root=None, limit=MAX_FILE):
    return parse_json(read_file(path, root=root, limit=limit))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
