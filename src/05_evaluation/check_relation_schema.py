#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核验发布包的实体链接和 23 种关系谓词端点约束。

用法：
  python src/05_evaluation/check_relation_schema.py --root WORK --release PACKAGE
"""

import argparse
import json
import os as _os
import sys
from pathlib import Path

_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
for _d in (_SRC, _os.path.join(_SRC, "common"), _os.path.join(_SRC, "01_extraction")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from common.cli import bootstrap as _bootstrap  # noqa: E402
from mazu_rules import RELATION_TYPE_RULES  # noqa: E402

_bootstrap()


def read_jsonl(path: Path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def index_jsonl(path: Path, key: str) -> dict:
    records = {}
    for row in read_jsonl(path):
        identifier = row[key]
        if identifier in records:
            raise ValueError(f"{path.name}: duplicate {key} {identifier}")
        records[identifier] = row
    return records


def check_release(release: Path) -> int:
    unified = release / "data/unified"
    provenance = release / "data/provenance"
    entities = index_jsonl(unified / "entities_unified.jsonl", "entities_unified_id")
    links = index_jsonl(unified / "links_unified.jsonl", "mention_id")
    relations = index_jsonl(unified / "relations_unified.jsonl", "relation_id")
    mentions = index_jsonl(provenance / "entity_mentions_public.jsonl", "mention_id")
    sources = index_jsonl(provenance / "source_records_public.jsonl", "source_id")

    valid_links = set()
    for mention_id, link in links.items():
        source = sources.get(link["source_id"])
        mention = mentions.get(mention_id)
        entity = entities.get(link["entities_unified_id"])
        if (
            source
            and mention
            and entity
            and source["volume"] == link["volume"] == mention["volume"]
            and mention["source_id"] == link["source_id"]
            and mention["entity_type"] == entity["entity_type"]
        ):
            valid_links.add(mention_id)

    invalid_relations = []
    for relation_id, relation in relations.items():
        allowed = RELATION_TYPE_RULES.get(relation["predicate"])
        endpoints = (relation["subject_mention_id"], relation["object_mention_id"])
        targets = (relation["subject_unified_id"], relation["object_unified_id"])
        if allowed is None or any(
            mention_id not in valid_links
            or links[mention_id]["source_id"] != relation["source_id"]
            or links[mention_id]["volume"] != relation["volume"]
            or links[mention_id]["entities_unified_id"] != target
            or entities[target]["entity_type"] not in allowed_types
            for mention_id, target, allowed_types in zip(endpoints, targets, allowed)
        ):
            invalid_relations.append(relation_id)

    print(f"实体链接 {len(links)} 条，有效 {len(valid_links)} 条")
    print(f"关系 {len(relations)} 条，端点核验失败 {len(invalid_relations)} 条")
    missing_links = sorted(mentions.keys() - links.keys())
    invalid_links = sorted(links.keys() - valid_links)
    for label, identifiers in (
        ("缺少实体链接", missing_links),
        ("无效实体链接", invalid_links),
        ("端点核验失败", invalid_relations),
    ):
        if identifiers:
            print(f"{label}（{len(identifiers)} 条，最多显示 10 条） {', '.join(identifiers[:10])}")
    return int(bool(missing_links or invalid_links or invalid_relations))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="核验发布包的实体链接和关系端点")
    args = parser.parse_args()
    return check_release(args.release)


if __name__ == "__main__":
    raise SystemExit(main())
