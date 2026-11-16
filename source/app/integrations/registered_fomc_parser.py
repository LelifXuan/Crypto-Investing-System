"""Reparse registered FOMC originals without changing the live macro parser version."""

import hashlib
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.integrations.macro_public_parser import (
    TITLE,
    MacroSourceError,
    canonical,
    english_day,
    plain,
    rate,
)
from app.schemas.research import EvidenceFact, ResearchHistory

POLICY_VERSION = "registered-fomc-document-v1"


def registered_policy_fact(html, statement, *, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    if not isinstance(html, str) or len(html) > 1000000:
        raise MacroSourceError("fed_document_oversized")
    match = re.search(
        r"<div\b[^>]*id=[\"\']article[\"\'][^>]*>(.*?)<div\b[^>]*id=[\"\']lastUpdate",
        html,
        re.S | re.I,
    )
    if not match:
        raise MacroSourceError("fed_document_layout_changed")
    article = match[1]

    def field(tag, name):
        rows = re.findall(
            rf"<{tag}\b[^>]*class=[\"\'][^\"\']*\b{name}\b[^\"\']*[\"\'][^>]*>(.*?)</{tag}>",
            article,
            re.S | re.I,
        )
        if len(rows) != 1:
            raise MacroSourceError("fed_document_header_changed")
        return plain(rows[0])

    day = english_day(field("p", "article__time"))
    if field("h3", "title") != TITLE:
        raise MacroSourceError("fed_document_not_policy_statement")
    release = re.search(
        r"<p\b[^>]*class=[\"\']releaseTime[\"\'][^>]*>([^<]*)", article, re.S | re.I
    )
    time = re.fullmatch(
        r"For release at (\d{1,2}):(\d{2}) ([ap])\.m\. (EDT|EST)",
        plain(release[1]) if release else "",
    )
    if not time or not 1 <= int(time[1]) <= 12 or int(time[2]) > 59:
        raise MacroSourceError("fed_document_release_clock_unknown")
    hour = int(time[1]) % 12 + (12 if time[3] == "p" else 0)
    announced = datetime(
        day.year,
        day.month,
        day.day,
        hour,
        int(time[2]),
        tzinfo=ZoneInfo("America/New_York"),
    )
    published = ResearchHistory.aware_utc(statement["published_at"])
    if (
        announced.tzname() != time[4]
        or announced.astimezone(UTC) != published
        or published > received_at
    ):
        raise MacroSourceError("fed_document_clock_mismatch")
    expected_path = "/newsevents/pressreleases/monetary" + day.strftime("%Y%m%d")
    url = urlsplit(statement["url"])
    if (
        url.scheme != "https"
        or url.netloc != "www.federalreserve.gov"
        or not re.fullmatch(re.escape(expected_path) + r"[a-z]\.htm", url.path)
        or url.query
        or url.fragment
    ):
        raise MacroSourceError("fed_document_identity_mismatch")
    body = plain(article).replace("‑", "-").replace("–", "-")
    rows = re.findall(
        r"[Tt]he Committee decided to (raise|lower|maintain) the target range "
        r"for the federal funds rate (.*?)(?:percent[,.;])",
        body,
    )
    if len(rows) != 1:
        raise MacroSourceError("fed_policy_sentence_unknown_or_ambiguous")
    action, clause = rows[0]
    bounds = re.search(r"(?:\bat|\bto)\s+(\d[\d./-]*)\s+to\s+(\d[\d./-]*)\s*$", clause)
    if not bounds:
        raise MacroSourceError("fed_target_range_unknown")
    lower, upper = rate(bounds[1]), rate(bounds[2])
    if not lower < upper or upper - lower > 5:
        raise MacroSourceError("fed_target_range_invalid")
    revision = re.search(r"id=[\"\']lastUpdate[\"\'][^>]*>\s*Last Update:\s*([^<]+)", html)
    updated = english_day(plain(revision[1])) if revision else None
    if (
        updated is None
        or updated < day
        or updated > received_at.astimezone(ZoneInfo("America/New_York")).date()
    ):
        raise MacroSourceError("fed_document_update_date_invalid")
    raw = canonical(
        {
            "parser_version": POLICY_VERSION,
            "source_url": statement["url"],
            "published_at": published.isoformat(),
            "document_date": str(day),
            "updated_date": str(updated),
            "action": action,
            "lower": str(lower),
            "upper": str(upper),
            "clause": clause,
        }
    )
    digest = hashlib.sha256(raw).hexdigest()
    return EvidenceFact(
        family="macro",
        asset="GLOBAL",
        metric="fed_target_range",
        source="federal_reserve",
        source_url=statement["url"],
        source_event_id="fomc:" + str(day),
        revision=digest,
        event_time=published,
        available_at=received_at,
        availability_basis="first_observed",
        values={"lower": lower, "upper": upper},
        unit="percentage_points",
        quality="reported",
        formula_version=POLICY_VERSION,
        metadata={
            "input_document": digest,
            "scope": "US_monetary_policy",
            "published_at": published.isoformat(),
            "action": action,
            "updated_date": str(updated),
            "original_first_print": "not_independently_proven",
            "decision_use": "official_document_context_only_no_surprise_or_direction",
        },
    ), raw
