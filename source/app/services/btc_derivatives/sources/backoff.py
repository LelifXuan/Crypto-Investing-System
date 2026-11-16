"""Durable request restrictions, independent of readable caches and market facts."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from app.services.btc_derivatives.sources.cache import LiveSourceCache

logger = logging.getLogger(__name__)
VERSION = "source-backoff.v1"


def _clock(value):
    if not isinstance(value, str):
        raise ValueError("backoff_clock_invalid")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("backoff_utc_required")
    return stamp.astimezone(timezone.utc)


def _epoch(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = str(value)
    if (
        len(text) > 15
        or not text.isascii()
        or not text.isdigit()
        or not 0 < int(text) <= 253402300799999
    ):
        return None
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(text))


def retry_after(value, now):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        if value.isascii() and value.isdigit():
            return now + timedelta(seconds=int(value))
        result = parsedate_to_datetime(value)
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


@dataclass(frozen=True)
class BackoffRecord:
    provider: str
    endpoint: str | None
    until: datetime
    checked_at: datetime
    reason: str
    failures: int = 1


class SourceDeferred(RuntimeError):
    pass


class SourceBackoff:
    def __init__(self, path: Path | None = None, *, clock=None, legacy_health_path=None):
        self.path = Path(path) if path else None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.records: dict[tuple[str, str | None], BackoffRecord] = {}
        self.load_error = None
        self.legacy_health_path = Path(legacy_health_path) if legacy_health_path else None
        self.legacy_imported = False
        self._recovering = set()
        self._seeding = False
        self._load_stamp = None
        self._load()

    def _load(self):
        if self.path is None or not self.path.exists():
            return
        try:
            stat = self.path.stat()
            self._load_stamp = (stat.st_mtime_ns, stat.st_size)
            if stat.st_size > 256 * 1024:
                raise ValueError("backoff_state_budget")
            body = json.loads(self.path.read_text(encoding="utf-8"))
            rows = body["records"]
            if body.get("version") != VERSION or not isinstance(rows, list) or len(rows) > 512:
                raise ValueError("backoff_state_shape")
            restored = {}
            for row in rows:
                provider, endpoint = row["provider"], row["endpoint"]
                if not re.fullmatch(r"[a-z0-9_-]{1,80}", provider) or (
                    endpoint is not None and not re.fullmatch(r"[a-z0-9_-]{1,80}", endpoint)
                ):
                    raise ValueError("backoff_identity_invalid")
                until, checked = _clock(row["until"]), _clock(row["checked_at"])
                if (
                    until < checked
                    or type(row["failures"]) is not int
                    or not 1 <= row["failures"] <= 64
                ):
                    raise ValueError("backoff_record_invalid")
                if (
                    not isinstance(row["reason"], str)
                    or not row["reason"]
                    or len(row["reason"]) > 120
                ):
                    raise ValueError("backoff_reason_invalid")
                key = (provider, endpoint)
                if key in restored:
                    raise ValueError("backoff_duplicate_identity")
                restored[key] = BackoffRecord(
                    provider, endpoint, until, checked, row["reason"], row["failures"]
                )
            self.records = restored
            self.legacy_imported = body.get("legacy_imported", False)
            if type(self.legacy_imported) is not bool:
                raise ValueError("backoff_legacy_marker_invalid")
            self.load_error = None
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.load_error = "backoff_state_unreadable"
            logger.error("source_backoff_state_unreadable: %s", exc)

    def _persist(self):
        if self.path is None or self._seeding:
            return
        try:
            LiveSourceCache._write(
                self.path,
                {
                    "version": VERSION,
                    "legacy_imported": self.legacy_imported,
                    "records": [asdict(r) for r in self.records.values()],
                },
            )
        except OSError as exc:
            logger.error(
                "source_backoff_state_persist_failed; in-memory restriction retained: %s", exc
            )

    def active(self, provider, endpoint=None):
        if self.load_error:
            # A corrupt state cannot be treated as an expired ban. A repaired
            # state is re-read; this method never overwrites the failed file.
            try:
                stat = self.path.stat()
                changed = (stat.st_mtime_ns, stat.st_size) != self._load_stamp
            except OSError:
                changed = False
            if changed:
                self._load()
        now = self.clock()
        keys = [(provider, None)] + ([(provider, endpoint)] if endpoint is not None else [])
        candidates = [
            self.records[k] for k in keys if k in self.records and self.records[k].until > now
        ]
        return max(candidates, key=lambda item: item.until, default=None)

    def check(self, provider, endpoint):
        self.active(provider, endpoint)
        self._seed_legacy()
        record = self.active(provider, endpoint)
        if self.load_error:
            raise SourceDeferred(self.load_error)
        if record:
            raise SourceDeferred(f"{record.reason}; retry_at={record.until.isoformat()}")

    def _seed_legacy(self):
        if self.legacy_imported or self.legacy_health_path is None or self.load_error:
            return
        body = LiveSourceCache._read(self.legacy_health_path, {})
        rows = body.get("providers", []) if isinstance(body, dict) else []
        if not isinstance(rows, list):
            rows = []
        self._seeding = True
        try:
            for row in rows[:32]:
                self._restore_legacy_row(row)
        finally:
            self._seeding = False
        self.legacy_imported = True
        self._persist()

    def _restore_legacy_row(self, row):
        if not isinstance(row, dict):
            return
        provider = row.get("provider")
        if not isinstance(provider, str) or not re.fullmatch(r"[a-z0-9_-]{1,80}", provider):
            return
        try:
            deadline = _clock(row.get("retry_after_at"))
        except (ValueError, TypeError):
            deadline = None
        if deadline is not None and deadline > self.clock():
            self.defer(provider, None, reason="restored_provider_deadline", until=deadline)
        endpoints = row.get("endpoint_retry_after")
        if isinstance(endpoints, dict):
            for endpoint, value in list(endpoints.items())[:64]:
                if not isinstance(endpoint, str) or not re.fullmatch(r"[a-z0-9_-]{1,80}", endpoint):
                    continue
                try:
                    deadline = _clock(value)
                except (ValueError, TypeError):
                    continue
                if deadline > self.clock():
                    self.defer(
                        provider, endpoint, reason="restored_endpoint_deadline", until=deadline
                    )
        message = row.get("last_error")
        message = message[:16000] if isinstance(message, str) else ""
        status = re.search(r"\bHTTP[ _](418|429|403|451)\b", message)
        if status:
            banned = re.search(r"banned until (\d{13})\b", message)
            until = _epoch(banned.group(1)) if banned else None
            try:
                attempted = _clock(row.get("last_attempt_at"))
            except (ValueError, TypeError):
                attempted = None
            if until is None and attempted is not None:
                until = attempted + timedelta(seconds=3600 if status.group(1) == "418" else 1800)
            # Old failures do not become new restrictions at import time.
            if until is not None and until <= self.clock():
                return
            self.defer(
                provider,
                None,
                reason=f"legacy_HTTP_{status.group(1)}",
                until=until,
                seconds=3600 if status.group(1) == "418" else 1800,
            )

    def begin_recovery(self, provider, endpoint):
        keys = [(provider, None), (provider, endpoint)]
        expired = {
            key for key in keys if key in self.records and self.records[key].until <= self.clock()
        }
        if expired & self._recovering:
            raise SourceDeferred("source_recovery_in_progress")
        self._recovering.update(expired)
        return expired

    def end_recovery(self, keys):
        self._recovering.difference_update(keys)

    def defer(self, provider, endpoint, *, reason, until=None, seconds=30):
        now = self.clock()
        old = self.records.get((provider, endpoint))
        count = min((old.failures if old else 0) + 1, 64)
        deadline = until if until is not None and until > now else now + timedelta(seconds=seconds)
        record = BackoffRecord(provider, endpoint, deadline, now, reason, count)
        if old and old.until > deadline:
            record = old
        self.records[(provider, endpoint)] = record
        self._persist()
        return record

    def response(self, provider, endpoint, response, payload):
        now, status = self.clock(), response.status_code
        payload = payload if isinstance(payload, dict) else {}
        code = payload.get("code")
        binance_limit = (
            provider == "binance_futures" and type(code) is int and code in {-1003, -1015}
        )
        bybit_limit = (
            provider == "bybit"
            and type(payload.get("retCode")) is int
            and payload["retCode"] in {10006, 10009}
        )
        rpc_error = payload.get("error")
        rpc_code = rpc_error.get("code") if isinstance(rpc_error, dict) else None
        deribit_limit = provider == "deribit" and type(rpc_code) is int and rpc_code == 10028
        okx_limit = provider == "okx" and code == "50011"
        server_retry = status >= 400 and response.headers.get("Retry-After") is not None
        if status not in {418, 429, 401, 402, 403, 451} and not any(
            (binance_limit, bybit_limit, deribit_limit, okx_limit, server_retry)
        ):
            return None
        provider_scope = (
            status in {418, 429, 403, 451} or binance_limit or bybit_limit or deribit_limit
        )
        deadline = retry_after(response.headers.get("Retry-After"), now)
        if provider == "binance_futures":
            message = payload.get("msg")
            match = (
                re.search(r"banned until (\d{13})\b", message) if isinstance(message, str) else None
            )
            banned = _epoch(match.group(1)) if match else None
            if banned:
                deadline = max(deadline or now, banned)
        if bybit_limit:
            reset = _epoch(response.headers.get("X-Bapi-Limit-Reset-Timestamp"))
            if reset:
                deadline = max(deadline or now, reset)
        seconds = 3600 if status == 418 else 1800 if status in {401, 402, 403, 451} else 60
        if provider == "bybit" and payload.get("retCode") == 10009:
            seconds = 1800
        reason = (
            f"HTTP_{status}"
            if status >= 400
            else f"business_limit_{rpc_code if deribit_limit else payload.get('retCode', code)}"
        )
        return self.defer(
            provider,
            None if provider_scope else endpoint,
            reason=reason,
            until=deadline,
            seconds=seconds,
        )

    def failed(self, provider, endpoint, reason):
        old = self.records.get((provider, endpoint))
        delay = min(30 * 2 ** min(old.failures if old else 0, 5), 900)
        return self.defer(provider, endpoint, reason=reason, seconds=delay)

    def succeeded(self, provider, endpoint):
        now = self.clock()
        changed = False
        for key in ((provider, endpoint), (provider, None)):
            # A success already in flight cannot erase a later restriction.
            old = self.records.get(key)
            if old is not None and old.until <= now:
                del self.records[key]
                changed = True
        if changed:
            self._persist()

    def endpoints(self, provider):
        now = self.clock()
        return {
            endpoint: record.until
            for (key, endpoint), record in self.records.items()
            if key == provider and endpoint is not None and record.until > now
        }
