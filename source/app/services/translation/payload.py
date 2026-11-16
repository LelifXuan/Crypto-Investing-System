"""Translation reuse follows source content, not the visibility of the UI."""

from app.services.translation.normalizer import (
    is_legacy_glossary_result,
    is_probably_mojibake,
    looks_like_english,
    normalize_segment,
)

TRANSLATION_FIELDS = (
    "translated_title",
    "translated_summary",
    "original_title",
    "original_summary",
    "translation_status",
    "translation_provider",
    "translation_target_language",
    "translation_error",
    "translation_retry_after",
    "translation_error_at",
)


def complete_translation(payload: dict | None, title: str | None, summary: str | None) -> bool:
    payload = payload or {}
    if payload.get("translation_status") != "translated":
        return False
    for field, source in (("title", title), ("summary", summary)):
        if f"original_{field}" in payload and normalize_segment(
            payload[f"original_{field}"] or ""
        ) != normalize_segment(source or ""):
            return False
        if looks_like_english(source):
            value = payload.get(f"translated_{field}")
            if (
                not value
                or is_probably_mojibake(value)
                or normalize_segment(value) == normalize_segment(source or "")
                or (
                    payload.get("translation_provider")
                    not in {"local", "local_glossary", "glossary"}
                    and is_legacy_glossary_result(source or "", value)
                )
            ):
                return False
    return True


def merge_translation_payload(existing, incoming, *, old_title, old_summary, title, summary):
    result = dict(incoming or {})
    same_source = all(
        normalize_segment(a or "") == normalize_segment(b or "")
        for a, b in ((old_title, title), (old_summary, summary))
    )
    if (
        same_source
        and complete_translation(existing, title, summary)
        and (
            not result.get("translation_target_language")
            or not existing.get("translation_target_language")
            or result["translation_target_language"] == existing["translation_target_language"]
        )
        and not complete_translation(result, title, summary)
    ):
        for key in TRANSLATION_FIELDS:
            if key in existing:
                result[key] = existing[key]
            else:
                result.pop(key, None)
    elif not same_source:
        # A legacy payload without source originals cannot prove that its
        # translation belongs to updated text. Never carry it to a new source.
        originals_match = all(
            f"original_{field}" in result
            and normalize_segment(result[f"original_{field}"] or "")
            == normalize_segment(source or "")
            for field, source in (("title", title), ("summary", summary))
        )
        if not originals_match or not complete_translation(result, title, summary):
            for key in TRANSLATION_FIELDS:
                result.pop(key, None)
            result.update(
                original_title=title or "",
                original_summary=summary or "",
                translation_status="pending"
                if looks_like_english(title) or looks_like_english(summary)
                else "skipped",
            )
    return result
