"""Validate JSONL records against the schema bundled with the release."""
import argparse
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.cli import bootstrap
from common.paths import p

UNIFIED = {
    "entities_unified.jsonl": "unifiedEntity",
    "relations_unified.jsonl": "unifiedRelation",
    "links_unified.jsonl": "unifiedLink",
}
PROVENANCE = {
    "source_records_public.jsonl": "sourceRecord",
    "entity_mentions_public.jsonl": "entityMentionBase",
    "relation_evidence_public.jsonl": "relationAssertion",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, help="release root, defaults to the workspace release directory")
    parser.add_argument("--schema", type=Path, help="override the schema bundled with the release")
    parser.add_argument("--unified-only", action="store_true",
                        help="validate the three unified JSONL files reported in the paper")
    bootstrap()
    args = parser.parse_args()
    release = args.release or p("release")
    current = (release / "data/unified").is_dir() or (release / "schema").is_dir()
    schema_path = args.schema or release / (
        "schema/mazu_scidata_schema.json" if current else "data/mazu_scidata_schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8-sig"))
    definitions = schema["$defs"]
    prefix = "data/unified" if current else "data"
    targets = [(f"{prefix}/{name}", definition) for name, definition in UNIFIED.items()]
    if not args.unified_only:
        if current:
            targets.extend((f"data/provenance/{name}", definition) for name, definition in PROVENANCE.items())
        else:
            for volume in ("DA", "BE", "DL"):
                targets.extend([
                    (f"data/{volume}/entity_mentions.jsonl", "entityMentionBase"),
                    (f"data/{volume}/relation_assertions.jsonl", "relationAssertion"),
                ])

    total = failures = 0
    print(f"Schema: {schema_path}\nRelease: {release}")
    for relative, definition in targets:
        if definition not in definitions:
            parser.error(f"Schema is missing definition: {definition}")
        validator = Draft202012Validator(
            {"$ref": "#/$defs/" + definition, "$defs": definitions},
            format_checker=FormatChecker(),
        )
        seen = bad = 0
        with (release / relative).open(encoding="utf-8-sig") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                seen += 1
                error = next(validator.iter_errors(json.loads(line)), None)
                if error is not None:
                    bad += 1
                    if bad <= 5:
                        print(f"  {relative}:{line_number} {error.json_path}: {error.message[:140]}")
        print(f"  {relative:<51} {seen:>6} records, {bad} invalid")
        total += seen
        failures += bad

    print(f"Total: {total} records, {total - failures} passed, {failures} invalid")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
