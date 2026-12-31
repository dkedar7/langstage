"""One server per workspace (gh #280).

The Board and its schedules live in ``<workspace>/.langstage/tasks.db``, and a starting
server puts unfinished tasks back in the queue. A second server in the same folder therefore
ran the first one's tasks again and fired every schedule twice. The lock is the operating
system's, so it goes away with the process however that ends; nothing is left to clean up.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)


# A server that is just stopping, or was killed (Windows drops a dead process's lock a
# moment later), gets this long to let go before a new one gives up.
_WAIT = 3.0


class WorkspaceInUseError(RuntimeError):
    """Another LangStage server is already running in this workspace."""


class WorkspaceLock:
    """Held while a server runs. Use as a context manager, or :meth:`release` it."""

    def __init__(self, workspace: Path) -> None:
        self._fd: int | None = None
        path = Path(workspace) / ".langstage" / "server.lock"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            logger.warning("could not open %s, so a second server won't be noticed: %s", path, exc)
            return
        try:
            _lock_soon(fd)
        except (BlockingIOError, PermissionError):
            os.close(fd)
            raise WorkspaceInUseError(
                f"another LangStage server is already running in {workspace}, and two would run "
                "the same tasks and schedules. Stop it, or pass a different --workspace"
            ) from None
        except OSError as exc:  # a file system without locks (some network drives)
            os.close(fd)
            logger.warning("could not lock %s, so a second server won't be noticed: %s", path, exc)
            return
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)  # closing the file drops the lock

    def __enter__(self) -> "WorkspaceLock":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _lock_soon(fd: int) -> None:
    deadline = time.monotonic() + _WAIT
    while True:
        try:
            return _lock(fd)
        except (BlockingIOError, PermissionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


if os.name == "nt":
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # PermissionError when another process has it

else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # BlockingIOError when taken
