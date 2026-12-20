# rat-version: 1.0.0
"""Exclusive kernel locks for dedicated, long-lived regular lock files."""

from contextlib import contextmanager
import errno
import os
import stat
import time


@contextmanager
def exclusive_file_lock(stream, *, blocking=True):
    """Lock a read/write regular file until the context exits.

    All participants must use the same persistent lock file. Never write to,
    replace or unlink that file while it is in use. Directory locks are not
    supported by this helper. A busy nonblocking lock raises BlockingIOError.
    """
    fd = stream.fileno()
    if not stream.readable() or not stream.writable() or not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError("a read/write regular lock file is required")
    if os.name == "nt":
        import msvcrt

        # _locking uses the current file position, and may lock past EOF. Use
        # byte zero even for an empty file, without writing or truncating it.
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno != errno.EACCES:
                    raise
                if not blocking:
                    raise BlockingIOError(errno.EAGAIN, "lock is held") from error
                # LK_LOCK has a fixed retry limit; preserve blocking flock's
                # wait-until-acquired contract instead of imposing a new limit.
                time.sleep(0.05)
            else:
                break
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _regular_lock_stat(path):
    info = os.lstat(path)
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or reparse:
        raise ValueError(f"refusing nonregular, linked or reparse-point lock file: {path}")
    return info


@contextmanager
def locked_file(path, *, blocking=True):
    """Open and lock the existing persistent path without truncation.

    Preserve O_NOFOLLOW on POSIX. Validate the final path against the open
    descriptor before and after acquisition, including Windows reparse points.
    As for exclusive_file_lock, no participant may replace or unlink the lock.
    """
    try:
        _regular_lock_stat(path)
    except FileNotFoundError:
        pass
    flags = (os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "r+b") as stream:
        def check_identity():
            if not os.path.samestat(os.fstat(stream.fileno()), _regular_lock_stat(path)):
                raise ValueError(f"lock file changed while opening or acquiring: {path}")

        check_identity()
        with exclusive_file_lock(stream, blocking=blocking):
            check_identity()
            yield
