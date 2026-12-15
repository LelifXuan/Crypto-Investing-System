"""Point-in-time equity research. Store each observed version before replacing the cache."""

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.repositories.research_documents import ResearchDocumentStore

log = logging.getLogger("uvicorn.error")
_FORMAT = "%Y%m%dT%H%M%S%fZ"


def _create(path: Path, body: bytes):
    # Link only after closing the temporary file. Concurrent publishers may
    # create identical observations, but may never replace a published one.
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            if path.read_bytes() != body:
                raise ValueError("conflicting equity observation") from None
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def _store(root):
    return ResearchDocumentStore(root / "equity-observations-v1" / "documents")


def record(root, kind, symbol, stamp, rows):
    """Record receipt UTC, never the trade date or a short-interest settlement date."""
    directory = root / "equity-observations-v1" / symbol / kind
    try:
        directory.mkdir(parents=True, exist_ok=True)
        key = stamp.astimezone(UTC).strftime(_FORMAT)
        body = json.dumps(
            {"symbol": symbol, "source": kind, "rows": [r.model_dump(mode="json") for r in rows]},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        digest = _store(root).put(body)
        receipt = directory / (key + ".ref")
        # Bind the timestamp to the receipt as well as the filename. A copied
        # or renamed reference must never backdate a later revision.
        reference = f"{key} {digest}".encode()
        if not receipt.exists():
            _create(receipt, reference)
        elif receipt.read_bytes() != reference:
            raise ValueError("conflicting equity receipt")
        return True
    except (OSError, ValueError):
        log.warning("equity_archive_failed source=%s symbol=%s", kind, symbol)
        return False


def lookup(root, kind, symbol, cutoff, validate, *, newer_than=None):
    """Read only observations known at cutoff. Never use today's cache as a fallback."""
    directory = root / "equity-observations-v1" / symbol / kind
    upper = cutoff.astimezone(UTC).strftime(_FORMAT)
    lower = newer_than.astimezone(UTC).strftime(_FORMAT) if newer_than else ""
    warning = None
    try:
        # The normal cache hit already verified its own receipt. Only decompress
        # documents written since then, including any missed cache replacements.
        receipts = sorted(
            (p for p in directory.glob("*.ref") if lower < p.stem <= upper), reverse=True
        )
    except OSError:
        return None, [], "归档目录读取失败"
    for receipt in receipts:
        try:
            stamp = datetime.strptime(receipt.stem, _FORMAT).replace(tzinfo=UTC)
            if stamp > cutoff or stamp.strftime(_FORMAT) != receipt.stem:
                raise ValueError("invalid observation timestamp")
            key, digest = receipt.read_text(encoding="ascii").split(" ")
            if key != receipt.stem:
                raise ValueError("observation time mismatch")
            body = _store(root).get(digest)
            raw = json.loads(body)
            if raw["symbol"] != symbol or raw["source"] != kind:
                raise ValueError("observation mismatch")
            return stamp, validate(raw["rows"], kind, stamp), warning
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            warning = "部分归档未通过核验"
            log.warning("equity_archive_invalid source=%s symbol=%s", kind, symbol)
    return None, [], warning or (None if newer_than else "截至该时点无可核验记录")
