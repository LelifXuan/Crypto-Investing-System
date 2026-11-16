"""Serialize archive admission across threads and local processes."""

import errno
import os
import threading
import time
from contextlib import contextmanager

_ROOT_LOCKS = {}
_ROOT_LOCKS_GUARD = threading.Lock()
LOCK_NAME = ".writer.lock"


class ResearchArchiveError(OSError):
    """Stable availability code without local paths or response content."""


@contextmanager
def archive_writer(root, *, timeout=10):
    with _ROOT_LOCKS_GUARD:
        local = _ROOT_LOCKS.setdefault(root.resolve(), threading.Lock())
    deadline = time.monotonic() + timeout
    if not local.acquire(timeout=timeout):
        raise ResearchArchiveError("research_archive_writer_busy")
    try:
        root.mkdir(parents=True, exist_ok=True)
        lock_path = root / LOCK_NAME
        if lock_path.is_symlink():
            raise ResearchArchiveError("research_archive_unsafe_path")
        with lock_path.open("a+b", buffering=0) as stream:
            if not stream.seek(0, os.SEEK_END):
                stream.write(b"0")
            while True:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    if time.monotonic() >= deadline:
                        raise ResearchArchiveError("research_archive_writer_busy") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        local.release()


def archive_files(root):
    """Count every regular file, including abandoned pending files; follow no links."""
    if not root.exists():
        return

    def fail(error):
        raise ResearchArchiveError("research_archive_inventory_unreadable") from error

    for directory, folders, files in os.walk(root, followlinks=False, onerror=fail):
        from pathlib import Path

        parent = Path(directory)
        if any((parent / folder).is_symlink() for folder in folders):
            raise ResearchArchiveError("research_archive_unsafe_path")
        for name in files:
            path = parent / name
            if path.is_symlink() or not path.is_file():
                raise ResearchArchiveError("research_archive_unsafe_path")
            if path != root / LOCK_NAME:
                yield path, path.stat()
