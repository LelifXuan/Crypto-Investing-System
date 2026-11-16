"""Trust planned supply independently from claimed, sellable or sold quantities."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit


def verified_supply_schedule(node, *, now: datetime | None = None) -> bool:
    # These rows were generated from a hardcoded monthly schedule without an
    # archived source. Retain them for audit, never promote them by date alone.
    if str(node.node_id).startswith("node:hype-whitepaper-"):
        return False
    payload = node.payload_json or {}
    provenance = payload.get("provenance") or {}
    if not isinstance(provenance, dict) or provenance.get("schedule_verified") is not True:
        return False
    try:
        source = urlsplit(str(provenance.get("source_url") or ""))
        verified = datetime.fromisoformat(str(provenance["verified_at"]).replace("Z", "+00:00"))
        if verified.tzinfo is None:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    document_hash = str(provenance.get("document_sha256") or "")
    return bool(
        source.scheme == "https"
        and source.hostname
        and not source.username
        and not source.password
        and re.fullmatch(r"[0-9a-f]{64}", document_hash)
        and verified <= (now or datetime.now(timezone.utc))
    )
