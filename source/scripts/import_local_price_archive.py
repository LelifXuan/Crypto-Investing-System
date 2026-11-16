"""Audit/import local crypto CSV files; raw source bytes remain reconstructible."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.local_price_archive import (  # noqa: E402
    MANIFEST_EVENT,
    archive_connection,
    file_spec,
    import_file,
    read_archive,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--export", dest="archive_id")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.archive_id:
        if args.apply or args.directory or args.output is None:
            parser.error("export requires only --database, --export and --output")
        with archive_connection(args.database) as connection:
            manifest, content = read_archive(connection, args.archive_id)
        with args.output.open("xb") as stream:
            stream.write(content)
        print(json.dumps({"exported": manifest["archive_id"], "sha256": manifest["source_sha256"]}))
        return 0
    if args.directory is None:
        if args.apply:
            parser.error("--apply requires --directory")
        with archive_connection(args.database) as connection:
            rows = connection.execute(
                "SELECT payload FROM event_store WHERE event_type=? ORDER BY event_id",
                (MANIFEST_EVENT,),
            ).fetchall()
        print(json.dumps([json.loads(row[0]) for row in rows], indent=2))
        return 0
    result = []
    for path in sorted(args.directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".csv", ".txt"):
            continue
        try:
            file_spec(path.name)
        except ValueError:
            continue
        result.append(import_file(args.database, path, apply=args.apply))
    if not result:
        parser.error("no supported local crypto price files")
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
