"""Single-process guard.

State lives in this process's memory, so running several workers (e.g.
`uvicorn --workers 4`) would silently split each user's streaks and
window across processes and miss alerts. The app takes an exclusive,
non-blocking OS lock on a file at startup; a second process using the
same file fails to start instead. The OS releases the lock if the
process dies, so a crash never leaves a stale lock behind.
"""

import os
import sys
from pathlib import Path


class LockFileError(RuntimeError):
    """The lock file can't be opened at all (missing folder, no access)."""


class ProcessLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        """Take the lock; False if another process holds it.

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
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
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
