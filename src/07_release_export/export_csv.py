"""Export the three unified JSONL files to UTF-8 CSV and check the round trip."""
import argparse
import csv
import json
from pathlib import Path
from codecs import BOM_UTF8
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.cli import bootstrap
from common.paths import p

FILES = ("entities_unified.jsonl", "relations_unified.jsonl", "links_unified.jsonl")


def cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, help="release root, defaults to the workspace release directory")
    parser.add_argument("--output", type=Path, help="CSV output directory outside the input package")
    parser.add_argument("--all-tables", action="store_true", help="also export the four provenance and resolution CSV tables")
    root = bootstrap()
    args = parser.parse_args()
    release = args.release or p("release")
    data = release / "data"
    if (data / "unified").is_dir() or (release / "schema").is_dir():
        data = data / "unified"
    public = data.name == "unified"
    out = args.output or (root / "csv" if public else data)
    if public and out.resolve().is_relative_to(release.resolve()):
        parser.error("Write CSV files outside the input package")
    paths = [data / name for name in FILES]
    if args.all_tables:
        if not public:
            parser.error("--all-tables requires the release package layout")
        paths.append(data.parent / "provenance" / "entity_mentions_public.jsonl")
        paths.extend(data.parent / "resolution" / name for name in (
            "canonical_entities.jsonl", "canonical_links.jsonl", "cross_volume_groups.jsonl",
        ))
    for path in paths:
        if not path.is_file():
            parser.error(f"Missing unified records: {path}")
    out.mkdir(parents=True, exist_ok=True)

    failed = False
    for source in paths:
        with source.open(encoding="utf-8-sig") as stream:
            records = [json.loads(line) for line in stream if line.strip()]
        columns = list(dict.fromkeys(key for record in records for key in record))
        encoding = "utf-8"
        original = source.with_suffix(".csv")
        if public and original.is_file():
            with original.open("rb") as raw:
                if raw.read(len(BOM_UTF8)) == BOM_UTF8:
                    encoding = "utf-8-sig"
            with original.open(encoding=encoding, newline="") as stream:
                header = next(csv.reader(stream), [])
            if len(header) == len(columns) and set(header) == set(columns):
                columns = header
        rows = [[cell(record.get(column)) for column in columns] for record in records]
        target = out / source.with_suffix(".csv").name
        with target.open("w", encoding=encoding, newline="") as stream:
            writer = csv.writer(stream, lineterminator="\r\n")
            writer.writerow(columns)
            writer.writerows(rows)
        with target.open(encoding=encoding, newline="") as stream:
            reader = csv.reader(stream)
            valid = next(reader) == columns and list(reader) == rows
        print(f"  {target.name:<26} {len(rows):>6} records, {'OK' if valid else 'FAIL'}")
        failed |= not valid
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
