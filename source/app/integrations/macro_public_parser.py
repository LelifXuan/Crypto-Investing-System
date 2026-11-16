"""Public macro contracts: published policy and observed vendor forecasts.

No current index is labelled first print. No forecast is labelled survey
consensus or pre-release without an independently comparable release clock.
"""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from app.schemas.research import EvidenceFact, ResearchHistory
from app.schemas.research_macro import METRICS, VendorForecast

RSS = "https://www.federalreserve.gov/feeds/press_monetary.xml"
POLICY_VERSION = "fed-policy-document-v1"
FORECAST_VERSION = "vendor-forecast-observation-v1"
TITLE = "Federal Reserve issues FOMC statement"


class MacroSourceError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain(value):
    parser = Text()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def latest_statement(raw, *, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    if len(raw) > 200000 or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise MacroSourceError("fed_feed_unsafe_or_oversized")
    try:
        root = ElementTree.fromstring(raw)
        if root.tag != "rss":
            raise ValueError("not RSS")
        candidates = []
        for item in root.findall("./channel/item"):
            if unescape(item.findtext("title", "")).strip() != TITLE:
                continue
            url = item.findtext("link", "").strip()
            if not re.fullmatch(
                r"https://www\.federalreserve\.gov/newsevents/pressreleases/monetary\d{8}[a-z]\.htm",
                url,
            ):
                raise ValueError("untrusted statement URL")
            published = ResearchHistory.aware_utc(
                parsedate_to_datetime(item.findtext("pubDate", ""))
            )
            candidates.append({"url": url, "published_at": published})
        if not candidates or len(candidates) > 30:
            raise ValueError("no bounded statements")
        latest = max(candidates, key=lambda row: row["published_at"])
        if not received_at - timedelta(days=365) <= latest["published_at"] <= received_at:
            raise ValueError("statement clock not known")
        return latest
    except (ValueError, TypeError, ElementTree.ParseError, AttributeError) as error:
        raise MacroSourceError("fed_feed_statement_or_clock_invalid") from error


def english_day(value):
    months = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
    match = re.fullmatch(r"(\w+) (\d{1,2}), (\d{4})", value)
    if not match or match[1] not in months:
        raise MacroSourceError("fed_document_date_invalid")
    return datetime(int(match[3]), months.index(match[1]) + 1, int(match[2])).date()


def rate(value):
    value = value.strip()
    fraction = re.fullmatch(r"([1-7])/([248])", value)
    if fraction:
        if int(fraction[1]) >= int(fraction[2]):
            raise MacroSourceError("fed_fraction_invalid")
        return Decimal(fraction[1]) / Decimal(fraction[2])
    match = re.fullmatch(r"(\d{1,3})(?:-(\d{1,2})/([248]))?", value)
    if match:
        result = Decimal(match[1])
        if match[2]:
            if int(match[2]) >= int(match[3]):
                raise MacroSourceError("fed_fraction_invalid")
            result += Decimal(match[2]) / Decimal(match[3])
    elif re.fullmatch(r"\d{1,3}\.\d{1,6}", value):
        result = Decimal(value)
    else:
        raise MacroSourceError("fed_rate_format_unknown")
    if not 0 <= result <= 100:
        raise MacroSourceError("fed_rate_outside_bounds")
    return result


def policy_fact(html, statement, *, received_at):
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
        r"The Committee decided to (raise|lower|maintain) the target range "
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


def reported_number(value, unit):
    if value == "":
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise MacroSourceError("forecast_quantity_requires_text")
    match = re.fullmatch(r"([+-]?\d{1,12}(?:\.\d{1,6})?)([%KM]?)", value)
    if (
        not match
        or (unit == "percentage_points" and match[2] != "%")
        or (unit == "persons" and match[2] == "%")
    ):
        raise MacroSourceError("forecast_unit_or_quantity_invalid")
    amount = Decimal(match[1]) * {"K": 1000, "M": 1000000, "%": 1, "": 1}[match[2]]
    if unit == "persons" and amount != amount.to_integral_value():
        raise MacroSourceError("forecast_count_not_integral")
    return amount


def forecasts(raw, *, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    if len(raw) > 1000000:
        raise MacroSourceError("forecast_document_oversized")
    try:
        rows = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise MacroSourceError("forecast_json_invalid") from error
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise MacroSourceError("forecast_document_schema_changed")
    result, seen = [], set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("title"), str)
            or not isinstance(row.get("country"), str)
        ):
            raise MacroSourceError("forecast_row_schema_changed")
        if row["country"] != "USD" or row["title"] not in METRICS:
            continue
        metric, unit = METRICS[row["title"]]
        try:
            at = ResearchHistory.aware_utc(datetime.fromisoformat(row["date"]))
        except (ValueError, TypeError, KeyError) as error:
            raise MacroSourceError("forecast_schedule_requires_known_timezone") from error
        if not received_at - timedelta(days=14) <= at <= received_at + timedelta(days=21):
            raise MacroSourceError("forecast_schedule_outside_weekly_bounds")
        identity = metric, at
        if identity in seen:
            raise MacroSourceError("forecast_duplicate_event")
        seen.add(identity)
        value, previous = (reported_number(row.get(key), unit) for key in ["forecast", "previous"])
        normalized = canonical(
            {
                "parser_version": FORECAST_VERSION,
                "row": {k: row[k] for k in ["title", "country", "date", "forecast", "previous"]},
            }
        )
        digest = hashlib.sha256(normalized).hexdigest()
        result.append(
            (
                VendorForecast(
                    metric=metric,
                    title=row["title"],
                    scheduled_at=at,
                    available_at=received_at,
                    value=value,
                    previous=previous,
                    unit=unit,
                    input_document=digest,
                ),
                normalized,
            )
        )
    if len(result) > 40:
        raise MacroSourceError("forecast_target_window_oversized")
    return result
