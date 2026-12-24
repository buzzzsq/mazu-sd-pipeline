#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三卷实体与关系抽取评估器（名称集合规程 v1）。

本入口实现《三卷实体与关系抽取评估规程》：

* 实体按篇内唯一的 ``(名称, 类型)`` 评分；
* 关系按篇内唯一的 ``(主语名称, 谓词, 宾语名称)`` 评分；
* 预测关系的名称只从实际引用的 mention_id 解析，不信任冗余端点字符串；
* 空字段、断裂端点和跨篇端点作为可追溯的无效预测，各计一个 FP；
* 输出逐键明细、逐篇计数、异常、输入指纹和顺序不变性验收结果。

示例::

    python metrics_protocol_v1.py \
      --release /path/to/v1.0.0 \
      --output /path/to/evaluation/result.json \
      --verify-order-invariance
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


PROTOCOL_VERSION = "name-key-v1.0"
EXPECTED_DOCUMENTS = {"DA": 39, "BE": 72, "DL": 71}
FULL_SCOPE = {"full", "完整", "include", "included"}
EXCLUDED_SCOPE = {"exclude", "excluded", "排除"}
UNKNOWN_SCOPE = {"unknown", "未知", "unverified", "未核实"}

EntityKey = Tuple[str, str, str]  # source_id, normalized name, entity_type
RelationKey = Tuple[str, str, str, str]  # source_id, subject, predicate, object


class EvaluationInputError(ValueError):
    """输入损坏、冲突或不满足规程的固定条件。"""


def normalize(value: Any) -> str:
    """只统一书写格式；空值不会变成字符串 ``None``/``null``。"""
    if value is None:
        return ""
    text = str(value).replace("\n", "")
    text = text.replace("‘", "'").replace("’", "'")
    text = text.replace("“", '"').replace("”", '"').replace("„", '"')
    text = text.replace("–", "-").replace("—", "--")
    chars: List[str] = []
    for char in text:
        code = ord(char)
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            chars.append(" ")
        else:
            chars.append(char)
    return "".join(chars).replace(" ", "").replace("　", "")


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _business_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in record.items() if not key.startswith("_origin_")}


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        raise EvaluationInputError(f"缺少输入文件：{path}")
    records: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise EvaluationInputError(f"JSONL 解析失败：{path}:{line_number}: {exc}") from exc
            if not isinstance(value, dict):
                raise EvaluationInputError(f"JSONL 行不是对象：{path}:{line_number}")
            value["_origin_line"] = line_number
            value["_origin_file"] = path.as_posix()
            value["_origin_sha256"] = sha256_bytes(stable_json(_business_record(value)).encode("utf-8"))
            records.append(value)
    return records


def read_documents(path: Path) -> List[Dict[str, str]]:
    if not path.is_file():
        raise EvaluationInputError(f"缺少文献清单：{path}")
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = [dict(row) for row in csv.DictReader(stream)]
    ids = [row.get("source_id", "") for row in rows]
    if any(not source_id for source_id in ids):
        raise EvaluationInputError("gold_documents.csv 含空 source_id")
    if len(ids) != len(set(ids)):
        raise EvaluationInputError("gold_documents.csv 含重复 source_id")
    return rows


def record_ref(record: Mapping[str, Any], id_field: str) -> Dict[str, Any]:
    return {
        "id": record.get(id_field),
        "file": record.get("_origin_file"),
        "line": record.get("_origin_line"),
        "record_sha256": record.get("_origin_sha256"),
    }


def deduplicate_stable_ids(
    records: Sequence[Dict[str, Any]], id_field: str, label: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """相同 ID 的相同记录去重；相同 ID 的冲突记录作为输入故障停止。"""
    seen: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    kept: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []
    for record in records:
        record_id = normalize(record.get(id_field))
        if not record_id:
            kept.append(record)
            continue
        payload_hash = sha256_bytes(stable_json(_business_record(record)).encode("utf-8"))
        previous = seen.get(record_id)
        if previous is None:
            seen[record_id] = (payload_hash, record)
            kept.append(record)
        elif previous[0] != payload_hash:
            raise EvaluationInputError(
                f"{label} 的同一 {id_field} 指向冲突记录：{record_id}；"
                f"行 {previous[1].get('_origin_line')} 与 {record.get('_origin_line')}"
            )
        else:
            anomalies.append({
                "code": "duplicate_identical_id",
                "record_kind": label,
                "record_id": record_id,
                "kept": record_ref(previous[1], id_field),
                "duplicate": record_ref(record, id_field),
            })
    return kept, anomalies


def _scope_value(value: Any) -> str:
    return normalize(value).lower()


def load_scope_manifest(
    path: Optional[Path], documents: Sequence[Mapping[str, str]]
) -> Tuple[Dict[str, Dict[str, str]], str]:
    """加载逐篇范围表；没有范围表时明确降级为“与现存清单一致度”。"""
    doc_ids = {row["source_id"] for row in documents}
    if path is None:
        return ({source_id: {
            "entity_scope": "full",
            "relation_scope": "full",
            "prediction_status": "release_snapshot_assumed_complete",
        } for source_id in doc_ids}, "existing_checklist_agreement")
    if not path.is_file():
        raise EvaluationInputError(f"范围表不存在：{path}")
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            rows: Any = list(csv.DictReader(stream))
    else:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(rows, dict):
            rows = rows.get("documents")
    if not isinstance(rows, list):
        raise EvaluationInputError("范围表必须是 CSV，或含 documents 数组的 JSON")
    scope: Dict[str, Dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise EvaluationInputError("范围表 documents 项必须是对象")
        source_id = normalize(row.get("source_id"))
        if source_id not in doc_ids:
            raise EvaluationInputError(f"范围表出现非金标准文献：{source_id}")
        if source_id in scope:
            raise EvaluationInputError(f"范围表重复文献：{source_id}")
        entity_scope = _scope_value(row.get("entity_scope"))
        relation_scope = _scope_value(row.get("relation_scope"))
        allowed = FULL_SCOPE | EXCLUDED_SCOPE | UNKNOWN_SCOPE
        if entity_scope not in allowed or relation_scope not in allowed:
            raise EvaluationInputError(f"范围表状态无效：{source_id}")
        prediction_status = _scope_value(row.get("prediction_status"))
        if prediction_status not in {"complete", "empty_confirmed", "完成", "确认空输出"}:
            raise EvaluationInputError(
                f"{source_id} 未确认预测已完成；输入故障不能静默按空集合评分"
            )
        scope[source_id] = {
            "entity_scope": entity_scope,
            "relation_scope": relation_scope,
            "prediction_status": prediction_status,
        }
    missing = sorted(doc_ids - set(scope))
    if missing:
        raise EvaluationInputError(f"范围表缺少 {len(missing)} 篇文献，首项：{missing[0]}")
    return scope, "verified_full_document_scope"


def is_included(scope: Mapping[str, Mapping[str, str]], source_id: str, metric: str) -> bool:
    return scope[source_id][f"{metric}_scope"] in FULL_SCOPE


def invalid_token(record: Mapping[str, Any], id_field: str) -> str:
    record_id = normalize(record.get(id_field))
    return record_id or f"missing:{record.get('_origin_sha256')}"


def _append_ref(bucket: Dict[Any, List[Dict[str, Any]]], key: Any, record: Mapping[str, Any], id_field: str) -> None:
    bucket[key].append(record_ref(record, id_field))


def _score_counts(tp: int, fp: int, fn: int) -> Dict[str, Any]:
    precision = None if tp + fp == 0 else tp / (tp + fp)
    recall = None if tp + fn == 0 else tp / (tp + fn)
    f1 = None if 2 * tp + fp + fn == 0 else 2 * tp / (2 * tp + fp + fn)
    return {
        "tp": tp, "fp": fp, "fn": fn,
        "precision": precision, "recall": recall, "f1": f1,
        "precision_pct": None if precision is None else round(precision * 100, 1),
        "recall_pct": None if recall is None else round(recall * 100, 1),
        "f1_pct": None if f1 is None else round(f1 * 100, 1),
    }


def _key_object(metric: str, key: Any) -> Dict[str, str]:
    if metric == "entity":
        source_id, name, entity_type = key
        return {"source_id": source_id, "name": name, "entity_type": entity_type}
    source_id, subject, predicate, obj = key
    return {"source_id": source_id, "subject": subject, "predicate": predicate, "object": obj}


def build_metric(
    metric: str,
    gold_records: Sequence[Dict[str, Any]],
    prediction_records: Sequence[Dict[str, Any]],
    mention_index: Mapping[str, Dict[str, Any]],
    documents: Mapping[str, Mapping[str, str]],
    scope: Mapping[str, Mapping[str, str]],
) -> Dict[str, Any]:
    included = {source_id for source_id in documents if is_included(scope, source_id, metric)}
    gold_refs: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    pred_refs: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    invalid: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []

    for record in gold_records:
        source_id = normalize(record.get("source_id"))
        if source_id not in included:
            continue
        if metric == "entity":
            name = normalize(record.get("mention_text"))
            entity_type = normalize(record.get("entity_type"))
            if not name or not entity_type:
                raise EvaluationInputError(f"金标准实体无法形成评分键：{record_ref(record, 'gold_entity_id')}")
            key: Any = (source_id, name, entity_type)
            _append_ref(gold_refs, key, record, "gold_entity_id")
        else:
            subject = normalize(record.get("subject"))
            predicate = normalize(record.get("predicate"))
            obj = normalize(record.get("object"))
            if not subject or not predicate or not obj:
                raise EvaluationInputError(f"金标准关系无法形成评分键：{record_ref(record, 'gold_relation_id')}")
            key = (source_id, subject, predicate, obj)
            _append_ref(gold_refs, key, record, "gold_relation_id")

    for record in prediction_records:
        source_id = normalize(record.get("source_id"))
        if source_id not in included:
            continue
        if metric == "entity":
            record_id = normalize(record.get("mention_id"))
            name = normalize(record.get("mention_text"))
            entity_type = normalize(record.get("entity_type"))
            reasons = []
            if not record_id:
                reasons.append("missing_mention_id")
            if not name:
                reasons.append("empty_mention_text")
            if not entity_type:
                reasons.append("missing_entity_type")
            if reasons:
                invalid.append({"metric": metric, "source_id": source_id,
                                "prediction_id": invalid_token(record, "mention_id"),
                                "reasons": reasons, "ref": record_ref(record, "mention_id")})
                continue
            key = (source_id, name, entity_type)
            _append_ref(pred_refs, key, record, "mention_id")
        else:
            record_id = normalize(record.get("relation_id"))
            predicate = normalize(record.get("predicate"))
            subject_id = normalize(record.get("subject_mention_id"))
            object_id = normalize(record.get("object_mention_id"))
            subject_record = mention_index.get(subject_id)
            object_record = mention_index.get(object_id)
            reasons = []
            if not record_id:
                reasons.append("missing_relation_id")
            if not predicate:
                reasons.append("missing_predicate")
            if not subject_id or subject_record is None:
                reasons.append("broken_subject_mention_id")
            if not object_id or object_record is None:
                reasons.append("broken_object_mention_id")
            subject_name = normalize(subject_record.get("mention_text")) if subject_record else ""
            object_name = normalize(object_record.get("mention_text")) if object_record else ""
            if subject_record and normalize(subject_record.get("source_id")) != source_id:
                reasons.append("cross_document_subject")
            if object_record and normalize(object_record.get("source_id")) != source_id:
                reasons.append("cross_document_object")
            if subject_record and not subject_name:
                reasons.append("empty_subject_mention_text")
            if object_record and not object_name:
                reasons.append("empty_object_mention_text")
            if reasons:
                invalid.append({"metric": metric, "source_id": source_id,
                                "prediction_id": invalid_token(record, "relation_id"),
                                "reasons": sorted(set(reasons)), "ref": record_ref(record, "relation_id")})
                continue
            stored_subject = normalize(record.get("subject_text"))
            stored_object = normalize(record.get("object_text"))
            if stored_subject and stored_subject != subject_name:
                anomalies.append({"code": "subject_text_differs_from_referenced_mention",
                                  "relation_id": record_id, "stored": stored_subject, "actual": subject_name})
            if stored_object and stored_object != object_name:
                anomalies.append({"code": "object_text_differs_from_referenced_mention",
                                  "relation_id": record_id, "stored": stored_object, "actual": object_name})
            key = (source_id, subject_name, predicate, object_name)
            _append_ref(pred_refs, key, record, "relation_id")

    gold_keys, pred_keys = set(gold_refs), set(pred_refs)
    details: List[Dict[str, Any]] = []
    per_document: Dict[str, Dict[str, int]] = {
        source_id: {"tp": 0, "fp": 0, "fn": 0, "gold_keys": 0, "prediction_keys": 0, "invalid_predictions": 0}
        for source_id in sorted(included)
    }
    for key in sorted(gold_keys | pred_keys):
        if key in gold_keys and key in pred_keys:
            status = "TP"
        elif key in pred_keys:
            status = "FP"
        else:
            status = "FN"
        source_id = key[0]
        per_document[source_id][status.lower()] += 1
        if key in gold_keys:
            per_document[source_id]["gold_keys"] += 1
        if key in pred_keys:
            per_document[source_id]["prediction_keys"] += 1
        details.append({"metric": metric, "status": status, "key": _key_object(metric, key),
                        "gold_records": sorted(gold_refs.get(key, []), key=stable_json),
                        "prediction_records": sorted(pred_refs.get(key, []), key=stable_json)})
    for item in invalid:
        source_id = item["source_id"]
        per_document[source_id]["fp"] += 1
        per_document[source_id]["prediction_keys"] += 1
        per_document[source_id]["invalid_predictions"] += 1

    tp = len(gold_keys & pred_keys)
    fp = len(pred_keys - gold_keys) + len(invalid)
    fn = len(gold_keys - pred_keys)
    counts = _score_counts(tp, fp, fn)
    counts.update({
        "n_documents": len(included),
        "gold_raw_rows": sum(1 for row in gold_records if normalize(row.get("source_id")) in included),
        "prediction_raw_rows": sum(1 for row in prediction_records if normalize(row.get("source_id")) in included),
        "gold_keys": len(gold_keys),
        "prediction_keys": len(pred_keys) + len(invalid),
        "valid_prediction_keys": len(pred_keys),
        "invalid_predictions": len(invalid),
    })
    if counts["gold_keys"] != tp + fn or counts["prediction_keys"] != tp + fp:
        raise AssertionError(f"{metric} 计数不守恒")
    return {"counts": counts, "details": details, "invalid": invalid,
            "anomalies": anomalies, "per_document": per_document}


def aggregate(
    documents: Mapping[str, Mapping[str, str]], entity: Mapping[str, Any], relation: Mapping[str, Any]
) -> Dict[str, Any]:
    by_volume: Dict[str, Any] = {}
    for volume in ("DA", "BE", "DL"):
        source_ids = {source_id for source_id, row in documents.items() if row.get("volume") == volume}

        def metric_total(result: Mapping[str, Any]) -> Dict[str, Any]:
            rows = [result["per_document"][source_id] for source_id in sorted(source_ids)
                    if source_id in result["per_document"]]
            value = _score_counts(sum(row["tp"] for row in rows), sum(row["fp"] for row in rows),
                                  sum(row["fn"] for row in rows))
            value["n_documents"] = len(rows)
            value["gold_keys"] = sum(row["gold_keys"] for row in rows)
            value["prediction_keys"] = sum(row["prediction_keys"] for row in rows)
            value["invalid_predictions"] = sum(row["invalid_predictions"] for row in rows)
            return value

        e = metric_total(entity)
        r = metric_total(relation)
        o = _score_counts(e["tp"] + r["tp"], e["fp"] + r["fp"], e["fn"] + r["fn"])
        by_volume[volume] = {"documents": len(source_ids), "entity": e, "relation": r, "overall": o}

    def sum_metric(metric: str) -> Dict[str, Any]:
        groups = [by_volume[volume][metric] for volume in ("DA", "BE", "DL")]
        value = _score_counts(sum(row["tp"] for row in groups), sum(row["fp"] for row in groups),
                              sum(row["fn"] for row in groups))
        value["n_documents"] = sum(row.get("n_documents", 0) for row in groups)
        value["gold_keys"] = sum(row.get("gold_keys", 0) for row in groups)
        value["prediction_keys"] = sum(row.get("prediction_keys", 0) for row in groups)
        value["invalid_predictions"] = sum(row.get("invalid_predictions", 0) for row in groups)
        return value

    all_entity = sum_metric("entity")
    all_relation = sum_metric("relation")
    all_overall = _score_counts(all_entity["tp"] + all_relation["tp"],
                                all_entity["fp"] + all_relation["fp"],
                                all_entity["fn"] + all_relation["fn"])
    return {
        "by_volume": by_volume,
        "all": {"documents": len(documents), "entity": all_entity,
                "relation": all_relation, "overall": all_overall},
    }


def evaluate_loaded(
    documents_list: Sequence[Dict[str, str]],
    gold_entities: Sequence[Dict[str, Any]],
    gold_relations: Sequence[Dict[str, Any]],
    predicted_entities: Sequence[Dict[str, Any]],
    predicted_relations: Sequence[Dict[str, Any]],
    scope: Mapping[str, Mapping[str, str]],
) -> Dict[str, Any]:
    documents = {row["source_id"]: row for row in documents_list}
    mentions, mention_anomalies = deduplicate_stable_ids(predicted_entities, "mention_id", "预测实体")
    relations, relation_anomalies = deduplicate_stable_ids(predicted_relations, "relation_id", "预测关系")
    mention_index = {normalize(row.get("mention_id")): row for row in mentions if normalize(row.get("mention_id"))}
    entity = build_metric("entity", gold_entities, mentions, mention_index, documents, scope)
    relation = build_metric("relation", gold_relations, relations, mention_index, documents, scope)
    summary = aggregate(documents, entity, relation)
    return {"summary": summary, "entity": entity, "relation": relation,
            "anomalies": mention_anomalies + relation_anomalies + entity["anomalies"] + relation["anomalies"]}


def _signature(evaluation: Mapping[str, Any]) -> str:
    compact = {
        "summary": evaluation["summary"],
        "entity_details": [{"status": row["status"], "key": row["key"]} for row in evaluation["entity"]["details"]],
        "relation_details": [{"status": row["status"], "key": row["key"]} for row in evaluation["relation"]["details"]],
        "entity_invalid": sorted(evaluation["entity"]["invalid"], key=stable_json),
        "relation_invalid": sorted(evaluation["relation"]["invalid"], key=stable_json),
    }
    return sha256_bytes(stable_json(compact).encode("utf-8"))


def verify_order_invariance(
    args: Tuple[Any, ...], baseline: Mapping[str, Any], seeds: Sequence[int] = (0, 1, 7, 42)
) -> Dict[str, Any]:
    baseline_signature = _signature(baseline)
    variants = [("reverse", None), *(('shuffle', seed) for seed in seeds)]
    signatures = []
    for kind, seed in variants:
        changed = []
        for sequence in args[:5]:
            values = list(sequence)
            if kind == "reverse":
                values.reverse()
            else:
                random.Random(seed).shuffle(values)
            changed.append(values)
        candidate = evaluate_loaded(*changed, *args[5:])
        signature = _signature(candidate)
        signatures.append({"order": kind, "seed": seed, "signature": signature})
        if signature != baseline_signature:
            raise AssertionError(f"输入顺序改变了评分结果：{kind} seed={seed}")
    return {"passed": True, "baseline_signature": baseline_signature, "variants": signatures}


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(stable_json(row) + "\n")


def write_details(directory: Path, evaluation: Mapping[str, Any], variant: str) -> None:
    rows = evaluation["entity"]["details"] + evaluation["relation"]["details"]
    write_jsonl(directory / f"key_details_{variant}.jsonl", rows)
    invalid = evaluation["entity"]["invalid"] + evaluation["relation"]["invalid"]
    write_jsonl(directory / f"invalid_predictions_{variant}.jsonl", sorted(invalid, key=stable_json))
    write_jsonl(directory / f"anomalies_{variant}.jsonl", sorted(evaluation["anomalies"], key=stable_json))
    with (directory / f"document_metrics_{variant}.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("source_id", "metric", "gold_keys", "prediction_keys", "invalid_predictions", "tp", "fp", "fn"))
        for metric in ("entity", "relation"):
            for source_id, row in sorted(evaluation[metric]["per_document"].items()):
                writer.writerow((source_id, metric, row["gold_keys"], row["prediction_keys"],
                                 row["invalid_predictions"], row["tp"], row["fp"], row["fn"]))


def validate_fixed_corpus(
    documents: Sequence[Mapping[str, str]],
    gold_entities: Sequence[Mapping[str, Any]],
    gold_relations: Sequence[Mapping[str, Any]],
) -> None:
    counts: Dict[str, int] = defaultdict(int)
    for row in documents:
        counts[row.get("volume", "")] += 1
    if dict(counts) != EXPECTED_DOCUMENTS:
        raise EvaluationInputError(f"文献数不是固定的 DA/BE/DL=39/72/71：{dict(counts)}")
    document_index = {row["source_id"]: row for row in documents}
    for field, records in (("n_entities", gold_entities), ("n_relations", gold_relations)):
        actual = Counter(row.get("source_id", "") for row in records)
        unexpected = actual.keys() - document_index.keys()
        if unexpected:
            raise EvaluationInputError(f"{field} 含文献清单之外的来源：{sorted(unexpected, key=str)}")
        for source_id, row in document_index.items():
            try:
                expected = int(row[field])
            except (KeyError, ValueError, TypeError) as exc:
                raise EvaluationInputError(f"{source_id} 的 {field} 无效") from exc
            if actual[source_id] != expected:
                raise EvaluationInputError(
                    f"{source_id} 的 {field} 与文献清单不符：{actual[source_id]} / {expected}"
                )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, help="同一版本发布包的 v1.0.0 目录")
    parser.add_argument("--root", type=Path, help="兼容参数；未给 --release 时使用 <root>/release")
    parser.add_argument("--output", type=Path, required=True, help="汇总 JSON 输出路径")
    parser.add_argument("--details-dir", type=Path, help="逐键明细目录；默认与汇总文件同级")
    parser.add_argument("--scope-manifest", type=Path, help="逐篇范围与完成状态表")
    parser.add_argument("--verify-order-invariance", action="store_true", help="逆序和固定种子乱序复算")
    parser.add_argument("--allow-nonstandard-corpus", action="store_true", help="仅供最小测试，跳过 182 篇固定数校验")
    options = parser.parse_args(argv)
    release = options.release or (options.root / "release" if options.root else None)
    if release is None:
        parser.error("必须指定 --release，或用 --root 指向含 release/ 的工作根")
    release = release.resolve()
    details_dir = (options.details_dir or options.output.with_suffix("").with_name(options.output.stem + "_details")).resolve()

    paths = {
        "documents": release / "validation/gold_standard/gold_documents.csv",
        "gold_entities": release / "validation/gold_standard/gold_entities.jsonl",
        "gold_relations": release / "validation/gold_standard/gold_relations.jsonl",
        "predicted_entities": release / "data/provenance/entity_mentions_public.jsonl",
        "predicted_relations": release / "data/provenance/relation_evidence_public.jsonl",
    }
    documents = read_documents(paths["documents"])
    gold_entities = read_jsonl(paths["gold_entities"])
    gold_relations = read_jsonl(paths["gold_relations"])
    predicted_entities = read_jsonl(paths["predicted_entities"])
    predicted_relations = read_jsonl(paths["predicted_relations"])
    if not options.allow_nonstandard_corpus:
        validate_fixed_corpus(documents, gold_entities, gold_relations)
    scope, comparison_mode = load_scope_manifest(options.scope_manifest, documents)

    common = (documents, gold_entities, gold_relations, predicted_entities, predicted_relations, scope)
    exact = evaluate_loaded(*common)
    order_check = None
    if options.verify_order_invariance:
        order_check = verify_order_invariance(common, exact)

    fingerprints = {name: {"path": path.as_posix(), "bytes": path.stat().st_size, "sha256": sha256_file(path)}
                    for name, path in paths.items()}
    result = {
        "protocol_version": PROTOCOL_VERSION,
        "evaluator_sha256": sha256_file(Path(__file__).resolve()),
        "comparison_mode": comparison_mode,
        "release": release.as_posix(),
        "input_fingerprints": fingerprints,
        "scope_manifest": None if options.scope_manifest is None else {
            "path": options.scope_manifest.resolve().as_posix(), "sha256": sha256_file(options.scope_manifest)
        },
        "normalization": "remove LF/spaces; normalize listed quotes/dashes; full-width ASCII to half-width",
        "exact": exact["summary"],
        "all": exact["summary"]["all"],
        "by_volume": exact["summary"]["by_volume"],
        "order_invariance": order_check,
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
    }
    result["result_signature"] = _signature(exact)
    write_json(options.output.resolve(), result)
    details_dir.mkdir(parents=True, exist_ok=True)
    write_details(details_dir, exact, "exact")
    write_json(details_dir / "input_fingerprints.json", fingerprints)
    write_json(details_dir / "reproducibility.json", {
        "protocol_version": PROTOCOL_VERSION,
        "result_signature": result["result_signature"],
        "order_invariance": order_check,
        "command": " ".join(sys.argv),
    })
    print(json.dumps({"output": options.output.resolve().as_posix(),
                      "details_dir": details_dir.as_posix(),
                      "comparison_mode": comparison_mode,
                      "exact": exact["summary"]["all"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
