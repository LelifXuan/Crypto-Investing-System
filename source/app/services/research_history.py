"""Read-only evidence paging; no refresh, network, archive IO or writer lock."""

import base64
import binascii
from datetime import datetime, timezone

from pydantic import ValidationError

from app.repositories.research_repository import ResearchRepository
from app.schemas.research_history import ResearchEvidenceCursor, ResearchEvidencePage


class ResearchHistoryError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def decode_cursor(value):
    try:
        if not 1 <= len(value) <= 1024:
            raise ValueError("cursor_size")
        data = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        return ResearchEvidenceCursor.model_validate_json(data)
    except (ValueError, TypeError, binascii.Error, ValidationError) as exc:
        raise ResearchHistoryError("research_history_cursor_invalid") from exc


def encode_cursor(value):
    return base64.urlsafe_b64encode(value.model_dump_json().encode()).decode().rstrip("=")


class ResearchEvidenceHistoryService:
    def __init__(self, database, *, clock=None):
        self.database = database
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def page(self, *, asset, family, as_of=None, cursor=None, limit=100):
        now = self.clock()
        after = decode_cursor(cursor) if cursor is not None else None
        try:
            scope = ResearchEvidenceCursor(
                asset=asset,
                family=family,
                as_of=as_of or (after.as_of if after else now),
                after_id="research:" + "0" * 64,
            )
        except (ValueError, ValidationError) as exc:
            raise ResearchHistoryError("research_history_scope_or_time_invalid") from exc
        if scope.as_of > now:
            raise ResearchHistoryError("research_history_time_not_yet_known")
        if after and (after.asset, after.family, after.as_of) != (
            scope.asset,
            scope.family,
            scope.as_of,
        ):
            raise ResearchHistoryError("research_history_cursor_scope_mismatch")
        if not 1 <= limit <= 200:
            raise ResearchHistoryError("research_history_limit_outside_1_200")
        try:
            async with self.database.session_factory() as session:
                records, next_id = await ResearchRepository(session).facts_page(
                    asset=asset,
                    family=family,
                    as_of=scope.as_of,
                    limit=limit,
                    after_id=after.after_id if after else None,
                )
        except ValueError as exc:
            code = str(exc)
            if code == "research_history_cursor_invalid":
                raise ResearchHistoryError(code) from exc
            raise ResearchHistoryError("research_history_stored_fact_invalid", 503) from exc
        return ResearchEvidencePage(
            asset=asset,
            family=family,
            as_of=scope.as_of,
            records=records,
            next_cursor=encode_cursor(scope.model_copy(update={"after_id": next_id}))
            if next_id
            else None,
        )
