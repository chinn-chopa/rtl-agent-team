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
