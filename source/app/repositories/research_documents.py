"""Content-addressed research input archive, independent of disposable caches.

Bytes are hashed before compression. No source URL, API key or user-supplied
filename participates in a filesystem path. Published references must never be
garbage-collected just because a page cache expired.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import shutil
import tempfile
import zlib
from pathlib import Path

from app.repositories.research_archive_lock import (
    ResearchArchiveError,
    archive_files,
    archive_writer,
)

MAX_DOCUMENT_BYTES = 16 * 1024 * 1024


class ResearchDocumentStore:
    def __init__(self, root: Path, *, max_storage_bytes=None, min_free_bytes=None):
        if max_storage_bytes is None or min_free_bytes is None:
            from app.core.config import settings

        self.root = Path(root)
        self.max_storage_bytes = (
            settings.research_archive_max_bytes if max_storage_bytes is None else max_storage_bytes
        )
        self.min_free_bytes = (
            settings.research_archive_min_free_bytes if min_free_bytes is None else min_free_bytes
        )
        if any(
            type(value) is not int or value < 0
            for value in (self.max_storage_bytes, self.min_free_bytes)
        ):
            raise ValueError("invalid_research_archive_limits")

    def _path(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid_research_document_hash")
        target = self.root / digest[:2] / f"{digest}.json.gz"
        if target.is_symlink() or target.parent.is_symlink():
            raise ResearchArchiveError("research_archive_unsafe_path")
        return target

    def put(self, content: bytes) -> str:
        if not content or len(content) > MAX_DOCUMENT_BYTES:
            raise ValueError("research_document_size_outside_limit")
        digest = hashlib.sha256(content).hexdigest()
        target = self._path(digest)
        if target.exists():
            self.get(digest)  # Detect corruption rather than blessing an old file.
            return digest
        compressed = gzip.compress(content, mtime=0)
        with archive_writer(self.root):
            if target.exists():
                self.get(digest)
                return digest
            used = sum(stat.st_size for _, stat in archive_files(self.root))
            if used + len(compressed) > self.max_storage_bytes:
                raise ResearchArchiveError("research_archive_quota_exceeded")
            if shutil.disk_usage(self.root).free - len(compressed) < self.min_free_bytes:
                raise ResearchArchiveError("research_archive_disk_reserve")
            return self._publish(digest, target, compressed)

    def _publish(self, digest, target, compressed):
        target.parent.mkdir(parents=True, exist_ok=True)
        # Link a completed, fsync'd file into place: readers never see partial
        # gzip bytes; concurrent publishers cannot overwrite an existing hash.
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, suffix=".pending")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(compressed)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                self.get(digest)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return digest

    def get(self, digest: str) -> bytes:
        try:
            with gzip.open(self._path(digest), "rb") as stream:
                content = stream.read(MAX_DOCUMENT_BYTES + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise ValueError("research_document_missing_or_corrupt") from exc
        if len(content) > MAX_DOCUMENT_BYTES or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("research_document_hash_mismatch")
        return content
