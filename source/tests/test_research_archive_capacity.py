"""Real filesystem admission, concurrent publishers and crash recovery."""

import gzip
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.repositories.research_archive_lock import ResearchArchiveError, archive_files
from app.repositories.research_documents import ResearchDocumentStore


def test_quota_rejects_new_bytes_but_existing_content_remains_readable_and_reusable(tmp_path):
    content = os.urandom(1024)
    limit = len(gzip.compress(content, mtime=0))
    store = ResearchDocumentStore(tmp_path, max_storage_bytes=limit, min_free_bytes=0)
    digest = store.put(content)
    with pytest.raises(ResearchArchiveError, match="research_archive_quota_exceeded"):
        store.put(b"another input")
    closed = ResearchDocumentStore(tmp_path, max_storage_bytes=0, min_free_bytes=2**63)
    assert closed.put(content) == digest and closed.get(digest) == content
    assert sum(stat.st_size for _, stat in archive_files(tmp_path)) == limit
    assert not list(tmp_path.rglob("*.pending"))


def test_disk_reserve_is_checked_before_publication_and_leaves_no_partial_object(
    tmp_path, monkeypatch
):
    content = b"new archive"
    size = len(gzip.compress(content, mtime=0))
    free = [100 + size - 1]
    monkeypatch.setattr(
        "app.repositories.research_documents.shutil.disk_usage",
        lambda _: SimpleNamespace(free=free[0]),
    )
    store = ResearchDocumentStore(tmp_path, max_storage_bytes=10000, min_free_bytes=100)
    with pytest.raises(ResearchArchiveError, match="research_archive_disk_reserve"):
        store.put(content)
    assert not list(tmp_path.rglob("*.gz"))
    free[0] += 1
    assert store.get(store.put(content)) == content


def test_threaded_distinct_publishers_share_one_capacity_boundary(tmp_path):
    store = ResearchDocumentStore(tmp_path, max_storage_bytes=1047, min_free_bytes=0)

    def publish(_):
        try:
            return store.put(os.urandom(1024))
        except ResearchArchiveError as exc:
            assert str(exc) == "research_archive_quota_exceeded"
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(publish, range(24)))
    assert len([item for item in results if item]) == 1
    assert len(list(tmp_path.rglob("*.gz"))) == 1
    assert sum(stat.st_size for _, stat in archive_files(tmp_path)) <= 1047


def test_separate_processes_cannot_over_admit_and_kernel_lock_survives_owner_exit(tmp_path):
    script = """
import os,sys
from pathlib import Path
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_archive_lock import ResearchArchiveError
store=ResearchDocumentStore(Path(sys.argv[1]),max_storage_bytes=1047,min_free_bytes=0)
try:store.put(os.urandom(1024));print('admitted')
except ResearchArchiveError as e:print(str(e))
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path)],
            cwd=Path(__file__).parents[1],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(6)
    ]
    try:
        outputs = [process.communicate(timeout=30) for process in processes]
        assert all(process.returncode == 0 for process in processes), outputs
        assert [out.strip() for out, _ in outputs].count("admitted") == 1
        assert len(list(tmp_path.rglob("*.gz"))) == 1
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    crash = """
import os,sys
from pathlib import Path
from app.repositories.research_archive_lock import archive_writer
with archive_writer(Path(sys.argv[1])):os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-c", crash, str(tmp_path)],
        cwd=Path(__file__).parents[1],
        check=True,
        timeout=30,
    )
    store = ResearchDocumentStore(tmp_path, max_storage_bytes=10000, min_free_bytes=0)
    assert store.get(store.put(b"after crash")) == b"after crash"


def test_abandoned_pending_bytes_count_towards_quota_and_failed_link_is_cleaned(
    tmp_path, monkeypatch
):
    (tmp_path / "orphan.pending").write_bytes(b"x" * 100)
    store = ResearchDocumentStore(tmp_path, max_storage_bytes=100, min_free_bytes=0)
    with pytest.raises(ResearchArchiveError, match="quota_exceeded"):
        store.put(b"new")
    assert (tmp_path / "orphan.pending").read_bytes() == b"x" * 100
    store.max_storage_bytes = 10000

    def fail(*args):
        raise OSError("simulated publication failure")

    monkeypatch.setattr("app.repositories.research_documents.os.link", fail)
    with pytest.raises(OSError, match="simulated"):
        store.put(b"new")
    assert [path.name for path in tmp_path.rglob("*.pending")] == ["orphan.pending"]
    assert not list(tmp_path.rglob("*.gz"))


@pytest.mark.parametrize("quota,reserve", [(-1, 0), (1, -1), (True, 0), (1.5, 0)])
def test_invalid_limits_rejected(tmp_path, quota, reserve):
    with pytest.raises(ValueError, match="invalid_research_archive_limits"):
        ResearchDocumentStore(tmp_path, max_storage_bytes=quota, min_free_bytes=reserve)
