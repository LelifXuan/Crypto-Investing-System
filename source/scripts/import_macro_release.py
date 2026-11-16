"""Validate a Codex BLS extraction, then explicitly import through the running API."""

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas.research_macro_import import MacroReleaseImport  # noqa: E402


def local_api(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise argparse.ArgumentTypeError("base URL must be a local API origin")
    return value.rstrip("/")


def load_packet(path):
    if path.stat().st_size > 2500000:
        raise ValueError("macro_release_input_too_large")
    return MacroReleaseImport.model_validate_json(path.read_bytes())


def publish_packet(packet, base_url, *, client=None):
    # Use the running application's writer gate, not a competing CLI SQLite writer.
    headers = {}
    if token := os.environ.get("RESEARCH_IMPORT_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"

    def publish(connection):
        response = connection.post(
            base_url + "/api/v1/research/macro-releases/import",
            json=packet.model_dump(mode="json"),
            headers=headers,
        )
        if response.status_code != 200:
            # Never echo response text, tokens or private local instance details.
            raise ValueError(f"macro_release_import_http_{response.status_code}")
        result = response.json()
        identity = result["receipt"]["import_id"]
        verification = connection.post(
            base_url + f"/api/v1/research/macro-releases/{identity}/verify", headers=headers
        )
        if verification.status_code != 200 or verification.json().get("matched") is not True:
            raise ValueError("macro_release_import_committed_but_verification_failed")
        return {"import": result, "verification": verification.json()}

    if client is not None:
        return publish(client)
    with httpx.Client(trust_env=False, timeout=60, follow_redirects=False) as connection:
        return publish(connection)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--base-url", type=local_api)
    args = parser.parse_args()
    if args.apply and not args.base_url:
        parser.error("--apply requires --base-url for the intended running instance")
    try:
        packet = load_packet(args.input)
        if args.apply:
            result = publish_packet(packet, args.base_url)
        else:
            result = {
                "mode": "validation_only_no_network_or_database_write",
                "release": packet.release,
                "reference_month": packet.reference_month,
                "measures": len(packet.measures),
                "provenance": packet.evidence_kind,
            }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError) as error:
        code = (
            str(error)
            if type(error) is ValueError and str(error).startswith("macro_")
            else ("macro_release_validation_or_transport_failed")
        )
        print(json.dumps({"error": code}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
