"""Cross-process advisory file lock (Windows + POSIX), stdlib only.

Concurrent handoff saves must not interleave. An in-process threading.Lock is not
enough: two agents (or two shells) are separate processes. This shim uses
msvcrt.locking on Windows and fcntl.flock on POSIX, both non-blocking, with a
bounded retry loop.
"""

from __future__ import annotations

import os
import time


class LockTimeout(RuntimeError):
    """Raised when the lock cannot be taken within the configured timeout."""


class FileLock:
    def __init__(self, path, timeout: float = 8.0, poll: float = 0.05):
        self.path = str(path)
        self.timeout = float(timeout)
        self.poll = float(poll)
        self._fd = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False

    def acquire(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
        except OSError:
            os.close(fd)
            raise
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._lock(fd)
                self._fd = fd
                return
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockTimeout(
                        "could not acquire handoff lock within %.1fs: %s" % (self.timeout, self.path)
                    )
                time.sleep(self.poll)

    def _lock(self, fd):
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def release(self):
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
