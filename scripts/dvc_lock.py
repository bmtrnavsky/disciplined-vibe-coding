"""Operating-system file locks that vanish when the process dies.

Used to keep one run per work folder and to keep audit log lines whole
when several agents write at once. The lock file may stay on disk; the
operating system releases the lock when its holder exits or is killed.
"""

import os
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class AlreadyLocked(Exception):
    """Another live process holds the lock."""


class FileLock:
    """Exclusive OS lock on ``path``; release in a context manager."""

    def __init__(self, path, blocking=False):
        self.path = Path(path)
        self.blocking = blocking
        self._handle = None

    def acquire(self):
        """Lock the file handle via msvcrt or flock; raise AlreadyLocked if busy and non-blocking."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"L")
                    handle.flush()
                handle.seek(0)
                mode = msvcrt.LK_NBLCK if not self.blocking else msvcrt.LK_LOCK
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), mode, 1)
                        break
                    except OSError:
                        if not self.blocking:
                            raise AlreadyLocked(str(self.path)) from None
                        time.sleep(0.01)
            else:
                flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
                try:
                    fcntl.flock(handle.fileno(), flags)
                except OSError:
                    raise AlreadyLocked(str(self.path)) from None
        except AlreadyLocked:
            handle.close()
            raise
        except BaseException:
            handle.close()
            raise
        self._handle = handle
        return self

    def release(self):
        """Unlock and close the held file handle, if any."""
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False
