"""Read-only archive inventory; a review list never authorizes deletion."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.schemas.research import ResearchModel


class ArchiveIssue(ResearchModel):
    root_id: str
    code: str


class ArchiveObject(ResearchModel):
    path: str
    compressed_bytes: int = Field(ge=0)
    sha256: str | None = None
    referenced_by: tuple[str, ...] = ()
    status: Literal["protected", "grace_period", "review_required", "blocked", "pending"]


class ResearchArchiveInventory(ResearchModel):
    schema_version: Literal["research-archive-inventory-v1"] = "research-archive-inventory-v1"
    created_at: datetime
    retention_policy: Literal["all_references_forever_unreferenced_30d_manual_review"] = (
        "all_references_forever_unreferenced_30d_manual_review"
    )
    deletion_supported: Literal[False] = False
    status: Literal["ready", "blocked"]
    event_type_counts: dict[str, int]
    roots_scanned: int
    inline_archive_events_excluded: int
    compressed_bytes: int
    unique_referenced_objects: int
    missing_optional_builtin_capture: bool
    objects: tuple[ArchiveObject, ...]
    issues: tuple[ArchiveIssue, ...]
