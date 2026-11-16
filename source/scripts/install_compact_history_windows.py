"""Install a verified candidate while the Windows application is stopped.

The upgraded application code must already be installed. This command checks
all rows, takes and verifies a fresh compressed backup, and refuses active or
uncheckpointed source databases. It retains a second, uncompressed rollback
copy alongside the candidate until an operator explicitly removes it.
"""

from __future__ import annotations

import argparse
import ctypes
import gzip
import hashlib
import json
import os
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.compact_strategy_history import _readonly, verify_snapshot  # noqa: E402

CHUNK_SIZE = 8 * 1024 * 1024
SIDECARS = ("-wal", "-shm", "-journal")


def _digest(stream: BinaryIO) -> str:
    digest = hashlib.sha256()
    stream.seek(0)
    while block := stream.read(CHUNK_SIZE):
        digest.update(block)
    return digest.hexdigest()


def _digest_path(path: Path) -> str:
    with path.open("rb") as stream:
        return _digest(stream)


def _assert_checkpointed(path: Path) -> None:
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError(f"compact_install_uncheckpointed:{sidecar.name}")


@contextmanager
def _lock_source(path: Path) -> Iterator[BinaryIO]:
    """Deny read/write opens while allowing Windows to rename the old file."""
    if os.name != "nt":
        raise RuntimeError("compact_install_requires_windows")
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    # GENERIC_READ, FILE_SHARE_DELETE, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL.
    handle = create(str(path), 0x80000000, 0x4, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "compact_install_source_in_use")
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, "rb") as stream:
        yield stream


def _verified_backup(source: BinaryIO, path: Path, expected_hash: str) -> int:
    partial = path.with_name(path.name + ".partial")
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"compact_install_backup_exists:{path}")
    created = False
    try:
        with partial.open("xb") as output:
            created = True
            digest = hashlib.sha256()
            source.seek(0)
            with gzip.GzipFile(
                filename="", mode="wb", fileobj=output, compresslevel=6, mtime=0
            ) as compressed:
                while block := source.read(CHUNK_SIZE):
                    digest.update(block)
                    compressed.write(block)
            output.flush()
            os.fsync(output.fileno())
        if digest.hexdigest() != expected_hash:
            raise ValueError("compact_install_source_changed_during_backup")
        with gzip.open(partial, "rb") as restored:
            if _digest(restored) != expected_hash:
                raise ValueError("compact_install_backup_verification_failed")
        # On Windows rename fails rather than overwrite if path appeared meanwhile.
        partial.rename(path)
        created = False
        return path.stat().st_size
    finally:
        if created:
            partial.unlink(missing_ok=True)


def _atomic_replace(source: Path, candidate: Path, rollback: Path) -> None:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    replace = kernel.ReplaceFileW
    replace.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    replace.restype = wintypes.BOOL
    if not replace(str(source), str(candidate), str(rollback), 0, None, None):
        raise OSError(ctypes.get_last_error(), "compact_install_atomic_replace_failed")


def _candidate_sidecars_clear(candidate: Path) -> None:
    for suffix in SIDECARS:
        sidecar = Path(str(candidate) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise FileExistsError(f"compact_install_candidate_sidecar_exists:{sidecar.name}")


def _remove_verification_sidecars(candidate: Path) -> None:
    # They did not exist before our read-only verification; do not discard a
    # nonempty WAL or rollback journal under any circumstances.
    _assert_checkpointed(candidate)
    for suffix in SIDECARS:
        Path(str(candidate) + suffix).unlink(missing_ok=True)


def _move_source_sidecars(source: Path, rollback: Path) -> list[tuple[Path, Path]]:
    moved: list[tuple[Path, Path]] = []
    try:
        for suffix in SIDECARS:
            old, archived = Path(str(source) + suffix), Path(str(rollback) + suffix)
            if old.exists():
                old.rename(archived)
                moved.append((old, archived))
        return moved
    except BaseException:
        for old, archived in reversed(moved):
            archived.rename(old)
        raise


def install(source: Path, candidate: Path, backup: Path, rollback: Path) -> dict[str, object]:
    """Install only after byte-verified backup and exclusive source locking."""
    if os.name != "nt":
        raise RuntimeError("compact_install_requires_windows")
    source, candidate = source.resolve(strict=True), candidate.resolve(strict=True)
    backup, rollback = backup.resolve(), rollback.resolve()
    if len({source, candidate, backup, rollback}) != 4 or os.path.samefile(source, candidate):
        raise ValueError("compact_install_paths_must_differ")
    if (
        source.drive.lower() != candidate.drive.lower()
        or source.drive.lower() != rollback.drive.lower()
    ):
        raise ValueError("compact_install_requires_same_volume")
    for path in (backup, rollback, *(Path(str(rollback) + suffix) for suffix in SIDECARS)):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"compact_install_destination_exists:{path}")
    _assert_checkpointed(source)
    _candidate_sidecars_clear(candidate)
    before_hash = _digest_path(source)
    try:
        with closing(_readonly(source)) as left, closing(_readonly(candidate)) as right:
            modes = (
                left.execute("PRAGMA journal_mode").fetchone()[0],
                right.execute("PRAGMA journal_mode").fetchone()[0],
            )
            if modes[0] != modes[1]:
                raise ValueError("compact_install_journal_mode_mismatch")
            tables = verify_snapshot(left, right)
            if "strategy_decision" not in tables:
                raise ValueError("compact_install_strategy_table_missing")
    finally:
        _remove_verification_sidecars(candidate)
    _assert_checkpointed(source)
    candidate_hash = _digest_path(candidate)
    moved: list[tuple[Path, Path]] = []
    with _lock_source(source) as original:
        _assert_checkpointed(source)
        if _digest(original) != before_hash:
            raise ValueError("compact_install_source_changed_since_verification")
        backup_size = _verified_backup(original, backup, before_hash)
        _assert_checkpointed(source)
        _candidate_sidecars_clear(candidate)
        if _digest_path(candidate) != candidate_hash:
            raise ValueError("compact_install_candidate_changed_since_verification")
        moved = _move_source_sidecars(source, rollback)
        try:
            _atomic_replace(source, candidate, rollback)
        except BaseException:
            # ReplaceFile can fail partway through a rename. Only restore
            # sidecars if the original file still occupies the source path.
            try:
                original_is_at_source = os.path.samestat(source.stat(), os.fstat(original.fileno()))
            except OSError:
                original_is_at_source = False
            if original_is_at_source:
                for old, archived in reversed(moved):
                    archived.rename(old)
            raise
        # The previous file remains open and protected; the installed file is
        # already visible, so a failure here must never silently undo new work.
        try:
            _assert_checkpointed(source)
            installed_hash = _digest_path(source)
            _assert_checkpointed(source)
            if installed_hash != candidate_hash:
                raise ValueError("installed_bytes_mismatch")
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"compact_install_post_swap_check_failed; rollback={rollback}"
            ) from exc
    return {
        "status": "installed",
        "source": str(source),
        "source_sha256_before": before_hash,
        "source_sha256_after": candidate_hash,
        "backup_gz": str(backup),
        "backup_bytes": backup_size,
        "rollback_raw": str(rollback),
        "tables_verified": len(tables),
        "strategy_rows": tables["strategy_decision"]["rows"],
        "archived_sidecars": [str(archived) for _, archived in moved],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--backup-gz", type=Path, required=True)
    parser.add_argument("--rollback-raw", type=Path, required=True)
    args = parser.parse_args()
    result = install(args.source, args.candidate, args.backup_gz, args.rollback_raw)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
