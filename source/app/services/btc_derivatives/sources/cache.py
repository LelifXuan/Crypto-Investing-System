from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.paths import app_paths
from app.services.btc_derivatives.snapshot_clock import clock


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class LiveSourceCache:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or app_paths.cache_dir / "btc_derivatives_live"
        self.raw_root = self.root / "raw"
        self.snapshot_path = self.root / "normalized_snapshot.json"
        self.health_path = self.root / "provider_health.json"
        self.history_path = self.root / "daily_history.json"

    @staticmethod
    def _write(path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f"{path.suffix}.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        # Windows can briefly deny atomic replacement while another process
        # holds a file without delete sharing. Preserve the previous cache and
        # retry only those OS errors, with a bounded 185ms total backoff. A real
        # permission failure still propagates; it must not look like a save.
        for attempt, delay in enumerate((0, 0.01, 0.025, 0.05, 0.1)):
            if delay:
                time.sleep(delay)
            try:
                temporary.replace(path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 4:
                    raise

    @staticmethod
    def _read(path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return default

    def write_raw(self, provider: str, endpoint: str, payload: Any) -> datetime:
        received = datetime.now(timezone.utc)
        self._write(
            self.raw_root / provider / f"{endpoint}.json",
            {"fetched_at": received.isoformat(), "payload": payload},
        )
        return received

    def read_raw(self, provider: str, endpoint: str, ttl_seconds: int) -> Any | None:
        cached = self._read(self.raw_root / provider / f"{endpoint}.json", None)
        if not cached:
            return None
        fetched_at = _parse(cached.get("fetched_at"))
        if fetched_at is None:
            return None
        age = (datetime.now(timezone.utc) - fetched_at).total_seconds()
        return cached.get("payload") if age <= ttl_seconds else None

    def read_raw_with_clock(self, provider: str, endpoint: str, ttl_seconds: int):
        """One atomic read retains the original receipt of a clockless source."""
        cached = self._read(self.raw_root / provider / f"{endpoint}.json", None)
        if not isinstance(cached, dict):
            return None
        try:
            clock = _parse(cached.get("fetched_at"))
        except (ValueError, TypeError, AttributeError):
            return None
        if (
            clock is None
            or clock.tzinfo is None
            or not -30 <= (datetime.now(timezone.utc) - clock).total_seconds() <= ttl_seconds
        ):
            return None
        return cached.get("payload"), clock

    def write_snapshot(self, payload: dict[str, Any]) -> None:
        self._write(self.snapshot_path, {**payload, "_cached_at": _now_iso()})

    def read_snapshot(self, max_age_seconds: int) -> dict[str, Any] | None:
        cached = self._read(self.snapshot_path, None)
        if not isinstance(cached, dict):
            return None
        # Assembly/cache age is operational, not a source observation. A closed
        # hourly window can be current for its contract while ending >30m ago.
        timestamp = clock(
            cached.get("_cached_at") if "_cached_at" in cached else cached.get("data_timestamp")
        )
        if timestamp is None:
            return None
        now = datetime.now(timezone.utc)
        age = (now - timestamp).total_seconds()
        observed = clock(cached.get("data_timestamp"))
        if cached.get("data_timestamp") is not None and observed is None:
            return None
        if (
            observed
            and not -30
            <= (now - observed).total_seconds()
            <= settings.btc_derivatives_hard_stale_max_seconds
        ):
            return None
        if not -30 <= age <= max_age_seconds:
            return None
        return {key: value for key, value in cached.items() if key != "_cached_at"}

    def write_health(self, payload: list[dict[str, Any]]) -> None:
        self._write(self.health_path, {"updated_at": _now_iso(), "providers": payload})

    def read_health(self) -> list[dict[str, Any]]:
        return self._read(self.health_path, {}).get("providers", [])

    def append_daily(self, point: dict[str, Any]) -> list[dict[str, Any]]:
        return self.append_daily_many([point])

    def append_daily_many(self, points: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One bounded read/replace for a history batch, not one per day."""
        history = self.read_history()
        if not points:
            return history
        for point in points:
            day = str(point.get("timestamp", ""))[:10]
            series_key = str(point.get("series_key") or "")
            history = [
                item
                for item in history
                if not (
                    str(item.get("timestamp", ""))[:10] == day
                    and str(item.get("series_key") or "") == series_key
                )
            ]
            history.append(point)
        history.sort(key=lambda item: str(item.get("timestamp", "")))
        history = history[-400:]
        self._write(self.history_path, history)
        return history

    def read_history(self) -> list[dict[str, Any]]:
        rows = self._read(self.history_path, [])
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
