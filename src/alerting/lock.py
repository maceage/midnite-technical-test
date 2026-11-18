"""Single-process guard.

State lives in this process's memory, so running several workers (e.g.
`uvicorn --workers 4`) would silently split each user's streaks and
window across processes and miss alerts. The app takes an exclusive,
non-blocking OS lock on a file at startup; a second process using the
same file fails to start instead. The OS releases the lock if the
process dies, so a crash never leaves a stale lock behind — though on
Windows the release can lag the process exit, so startup waits briefly.
"""

import os
import sys
import time
from pathlib import Path

#: How long startup keeps trying for the lock: long enough for Windows to
#: release a just-crashed process's lock, short enough that a second
#: worker fails promptly.
STARTUP_WAIT_SECONDS = 5.0


class LockFileError(RuntimeError):
    """The lock file can't be opened at all (missing folder, no access)."""


class ProcessLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self, wait: float = 0.0) -> bool:
        """Take the lock, retrying for up to `wait` seconds; False if
        another process still holds it.

        Raises LockFileError if the file can't be opened, e.g. its folder
        doesn't exist or another user owns it.
        """
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise LockFileError(
                f"cannot open lock file {self.path}: {exc.strerror}; set "
                "ALERTING_LOCK_FILE to a writable path"
            ) from exc
        deadline = time.monotonic() + wait
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                os.close(fd)
                return False
            time.sleep(0.05)
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        if sys.platform == "win32":
            import msvcrt

            os.lseek(self._fd, 0, os.SEEK_SET)
            msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._fd, fcntl.LOCK_UN)
        os.close(self._fd)
        self._fd = None


def _try_lock(fd: int) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True
