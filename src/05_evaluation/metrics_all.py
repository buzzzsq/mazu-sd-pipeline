#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""复算发布包的精确名称集合抽取指标与人工消歧一致率。

用法：
    python src/05_evaluation/metrics_all.py --root WORK --release PACKAGE --output WORK/quality.json
"""
import argparse
import collections
import io
import json
import os as _os
import sys
from pathlib import Path

_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
for _d in (_SRC, _os.path.join(_SRC, "common"), _os.path.join(_SRC, "01_extraction")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from common.cli import bootstrap as _bootstrap  # noqa: E402
import metrics_protocol_v1 as name_keys  # noqa: E402

_bootstrap()


def resolution_agreement(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    groups = collections.defaultdict(list)
    seen = set()
    for row in data["材料"]:
        judgment = row["项目判断"]
        reference = row["最终判断"]
        if judgment not in {"同一对象", "不同对象"} or reference not in {"同一对象", "不同对象"}:
            raise ValueError("Missing or unknown judgment: " + row["编号"])
        if row["编号"] in seen:
            raise ValueError("Duplicate assessment pair: " + row["编号"])
        seen.add(row["编号"])
        correct = judgment == reference
        if correct != row["项目判断正确"]:
            raise ValueError("Inconsistent judgment flag: " + row["编号"])
        groups[row["评估层"]].append(correct)

    def summarize(values):
        correct = sum(values)
        return {
            "pairs": len(values),
            "correct": correct,
            "incorrect": len(values) - correct,
            "agreement_pct": round(100 * correct / len(values), 2),
        }

    return {
        **summarize([value for values in groups.values() for value in values]),
        "by_stratum": {key: summarize(values) for key, values in sorted(groups.items())},
    }


def evaluate_release(release: Path) -> dict:
    gold = release / "validation/gold_standard"
    provenance = release / "data/provenance"
    documents = name_keys.read_documents(gold / "gold_documents.csv")
    gold_entities = name_keys.read_jsonl(gold / "gold_entities.jsonl")
    gold_relations = name_keys.read_jsonl(gold / "gold_relations.jsonl")
    name_keys.validate_fixed_corpus(documents, gold_entities, gold_relations)
    predicted_entities = name_keys.read_jsonl(provenance / "entity_mentions_public.jsonl")
    predicted_relations = name_keys.read_jsonl(provenance / "relation_evidence_public.jsonl")
    scope, comparison_mode = name_keys.load_scope_manifest(None, documents)
    result = name_keys.evaluate_loaded(
        documents, gold_entities, gold_relations, predicted_entities, predicted_relations, scope,
    )
    return {
        "protocol_version": name_keys.PROTOCOL_VERSION,
        "comparison_mode": comparison_mode,
        **result["summary"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="发布包根目录（含 manifest.json）")
    parser.add_argument("--output", type=Path, help="将评估结果写入 JSON 文件（须位于发布包目录之外）")
    args = parser.parse_args()

    release = args.release.resolve()
    if args.output and (args.output.resolve() == release or release in args.output.resolve().parents):
        parser.error("Evaluation outputs must be outside the input package")

    report = evaluate_release(release)
    manual = release / "validation/manual_disambiguation/manual_disambiguation.json"
    if manual.is_file():
        report["manual_disambiguation"] = resolution_agreement(manual)

    details = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(details + "\n", encoding="utf-8")
    print(details)
    return 0


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    sys.exit(main())
