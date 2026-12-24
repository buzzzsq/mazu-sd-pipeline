#!/usr/bin/env python3
"""
build_unified_graph.py — 三卷聚合统一知识图谱

基于 cross_volume 的跨卷消歧结果，将 DA/DL/BE 三卷数据
合并为统一的妈祖知识图谱。

输入:
  - 3 个 release/canonical_entities.jsonl
  - 3 个 release/canonical_links.jsonl
  - 3 个 release/merge_map.json
  - 912 per-source JSONs (relations)
  - cross_volume_groups_final.jsonl

输出:
  - unified_entities.jsonl
  - unified_links.jsonl
  - unified_relations.jsonl
  - unified_summary.json
"""

import argparse
import json
import sys
from pathlib import Path
from collections import defaultdict, Counter
from datetime import datetime, timezone

# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

ROOT = _bootstrap()  # SD 工作根；下游 p('unified_graph') / ... 不变

# ── Paths ──────────────────────────────────────────────
VOLUME_CONFIG = {
    "DA": {
        "release_dir": p('volume_disambiguation') / "reports" / "disambiguation" / "release",
        "source_dir": p('volume_disambiguation') / "data" / "aligned_full",
        "source_pattern": "MAZU_DA_*.json",
        "entity_prefix_set": {"CD_MAZU", "TM_MAZU", "CE_MAZU", "CL_MAZU",
                              "CP_MAZU", "CT_MAZU", "CA_MAZU", "CH_MAZU",
                              "CO_MAZU", "CC_MAZU"},
    },
    "DL": {
        "release_dir": p('volume_disambiguation.DL.release'),
        "source_dir": p('volume_disambiguation.DL.aligned'),
        "source_pattern": "MAZU_DL_*.json",
        "entity_prefix_set": {"CD_DL", "TM_DL", "CE_DL", "CL_DL",
                              "CP_DL", "CT_DL", "CA_DL", "CH_DL",
                              "CO_DL", "CC_DL"},
    },
    "BE": {
        "release_dir": p('volume_disambiguation.BE.release'),
        "source_dir": p('volume_disambiguation.BE.aligned'),
        "source_pattern": "MAZU_BE_*.json",
        "entity_prefix_set": {"CD_BE", "TM_BE", "CE_BE", "CL_BE",
                              "CP_BE", "CT_BE", "CA_BE", "CH_BE",
                              "CO_BE", "CC_BE"},
    },
}

CROSS_VOLUME_GROUPS = p('cross_volume') / "data" / "aligned" / "global" / "cross_volume_groups_final.jsonl"

OUTPUT_DIR = p('unified_graph') / "data"
REPORT_DIR = p('unified_graph') / "reports"

# ── Type → unified ID prefix ──────────────────────────
TYPE_TO_PREFIX = {
    "Deity":          "CD",
    "Temple":         "TM",
    "Location":       "CL",
    "Person":         "CP",
    "Event":          "CE",
    "Time":           "CT",
    "Artifact":       "CA",
    "HonorificTitle": "CH",
    "Organization":   "CO",
    "Concept":        "CC",
}


def load_jsonl(path):
    """Load a .jsonl file, return list of dicts."""
    records = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def load_json(path):
    """Load a .json file."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ═══════════════════════════════════════════════════════
# Phase 1: Load merge maps
# ═══════════════════════════════════════════════════════

def load_merge_maps():
    """Load merge_map.json from each volume.
    Returns dict: canonical_id → surviving_canonical_id (chain-resolved).
    """
    print("── Loading merge maps ──")
    all_maps = {}
    for vol, cfg in VOLUME_CONFIG.items():
        mm_path = cfg["release_dir"] / "merge_map.json"
        if mm_path.exists():
            raw = load_json(mm_path)
            # Resolve chains (A→B→C → A→C)
            resolved = {}
            for k, v in raw.items():
                cur = v
                visited = {k}
                while cur in raw:
                    if cur in visited:
                        break  # cycle guard
                    visited.add(cur)
                    cur = raw[cur]
                resolved[k] = cur
            all_maps.update(resolved)
            print(f"  {vol}: {len(raw)} entries ({len(resolved)} chain-resolved)")
        else:
            print(f"  {vol}: no merge_map.json")
    return all_maps


# ═══════════════════════════════════════════════════════
# Phase 2: Load canonical entities and links
# ═══════════════════════════════════════════════════════

def load_volume_data(merge_map):
    """Load canonical_entities and canonical_links from each volume.
    Returns:
      entities: dict[canonical_id] = entity_record
      mention_to_canonical: dict[mention_id] = resolved_canonical_id
      links: list of link records (with resolved canonical_id)
    """
    print("\n── Loading canonical entities & links ──")
    entities = {}
    mention_to_canonical = {}
    all_links = []

    for vol, cfg in VOLUME_CONFIG.items():
        ent_path = cfg["release_dir"] / "canonical_entities.jsonl"
        link_path = cfg["release_dir"] / "canonical_links.jsonl"

        vol_entities = {}
        for e in load_jsonl(ent_path):
            e["_volume"] = vol
            vol_entities[e["canonical_id"]] = e

        # Only keep non-deprecated entities
        active = {}
        deprecated_count = 0
        for cid, e in vol_entities.items():
            if e.get("deprecated"):
                deprecated_count += 1
            else:
                active[cid] = e

        print(f"  {vol}: {len(vol_entities)} total entities, {len(active)} active, {deprecated_count} deprecated")

        entities.update(active)

        # Load links, resolve through merge_map
        vol_links = load_jsonl(link_path)
        resolved_links = []
        broken = 0
        for link in vol_links:
            cid = link["canonical_id"]
            # Step 1: resolve through merge_map
            resolved_cid = merge_map.get(cid, cid)
            # Step 2: if the resolved entity is itself deprecated, resolve further
            if resolved_cid in vol_entities and vol_entities[resolved_cid].get("deprecated"):
                resolved_cid = vol_entities[resolved_cid].get("merged_into", resolved_cid)
                # Try merge_map again
                resolved_cid = merge_map.get(resolved_cid, resolved_cid)
            # Step 3: check if final target exists in active entities
            if resolved_cid not in active:
                broken += 1

            link["_resolved_canonical_id"] = resolved_cid
            link["_volume"] = vol
            resolved_links.append(link)
            mention_to_canonical[link["mention_id"]] = resolved_cid

        all_links.extend(resolved_links)
        print(f"    {len(vol_links)} links, {broken} broken (unresolved)")

    return entities, mention_to_canonical, all_links


# ═══════════════════════════════════════════════════════
# Phase 3: Build canonical_id → unified_id mapping
# ═══════════════════════════════════════════════════════

def build_unified_mapping(entities, merge_map, link_stats, *, groups_path=None):
    """Load cross_volume_groups and build canonical_id → unified_group mapping.
    Also builds the unified entities.
    """
    print("\n── Building unified entity mapping ──")
    cv_groups = load_jsonl(groups_path or CROSS_VOLUME_GROUPS)
    print(f"  Loaded {len(cv_groups)} cross-volume groups")

    canonical_to_unified = {}  # (volume, canonical_id) → unified_id
    unified_entities = []

    # Count sequence per entity type for ID assignment
    type_counters = defaultdict(int)

    for g in cv_groups:
        etype = g["entity_type"]
        prefix = TYPE_TO_PREFIX.get(etype, "XX")

        # 预解析成员:区分存活 canonical 与已废弃 canonical(经 merge_map 合并)
        active_members = []
        skipped_deprecated = 0
        for ve in g["volume_entities"]:
            cid = ve["canonical_id"]
            resolved_cid = merge_map.get(cid, cid)
            if cid == resolved_cid:
                if link_stats.get((ve["volume"], cid), (0, 0))[0] == 0:
                    continue                    # 无提及链接的成员不计入
                active_members.append(ve)
            else:
                skipped_deprecated += 1

        # 全为已废弃成员的分组(如 天后海神→CD_MAZU_0501 已并入 妈祖/CD_MAZU_0454):
        # 其提及已由 canonical_links 阶段的 merge_map 解析到存活 canonical。
        # 若再为其创建独立 unified 实体,会覆盖存活 canonical 的 (volume, canonical) 映射,
        # 劫持 DA 妈祖提及 → 解析到错误的统一实体。故跳过整组,不建立任何映射。
        if not active_members:
            continue

        type_counters[prefix] += 1
        unified_id = f"UM_{prefix}_{type_counters[prefix]:05d}"

        volumes = sorted(set(e["volume"] for e in active_members))

        # 仅对存活成员建立 (volume, canonical) → unified_id 映射
        for ve in active_members:
            canonical_to_unified[(ve["volume"], ve["canonical_id"])] = unified_id

        # Collect source entity details from active entities
        source_entities = []
        total_mentions = 0
        for ve in active_members:
            n_link, n_src = link_stats.get((ve["volume"], ve["canonical_id"]), (0, 0))
            source_entities.append({
                "canonical_id": ve["canonical_id"],
                "volume": ve["volume"],
                "primary_name": ve["primary_name"],
                "source_count": n_src,
                "source_evidence_count": n_link,
            })
            total_mentions += n_link

        representative_name = g["representative_name"]
        member_properties = [
            (member, entities.get(member["canonical_id"], {}).get("canonical_properties") or {})
            for member in active_members
        ]
        _, primary_properties = max(
            member_properties,
            key=lambda item: (
                item[0]["primary_name"] == representative_name,
                sum(value not in (None, "", [], {}) for value in item[1].values()),
            ),
        )

        is_cross_volume = len(volumes) > 1

        unified_entities.append({
            "unified_id": unified_id,
            "entity_type": etype,
            "primary_name": representative_name,
            "volumes": volumes,
            "domain_category": "cross_volume" if is_cross_volume else "single_volume",
            "total_mentions": total_mentions,
            "source_entities": source_entities,
            "unified_properties": primary_properties.copy(),
            "cross_volume_group_id": g["group_id"],
        })

    print(f"  Built {len(unified_entities)} unified entities")
    cross_vol = sum(1 for ue in unified_entities if ue["domain_category"] == "cross_volume")
    print(f"    cross_volume: {cross_vol}, single_volume: {len(unified_entities) - cross_vol}")
    print(f"  canonical_to_unified map: {len(canonical_to_unified)} entries")

    return canonical_to_unified, unified_entities


# ═══════════════════════════════════════════════════════
# Phase 4: Build unified links
# ═══════════════════════════════════════════════════════

def build_unified_links(all_links, mention_to_canonical, canonical_to_unified, entities):
    """Remap all canonical_links to unified entity IDs."""
    print("\n── Building unified links ──")
    unified_links = []
    broken = 0
    not_found_cids = Counter()

    for link in all_links:
        mention_id = link["mention_id"]
        resolved_cid = link["_resolved_canonical_id"]
        vol = link["_volume"]

        # Find unified ID
        unified_id = canonical_to_unified.get((vol, resolved_cid))
        if unified_id is None:
            # Try without volume
            for v in ["DA", "DL", "BE"]:
                uid = canonical_to_unified.get((v, resolved_cid))
                if uid:
                    unified_id = uid
                    break

        if unified_id is None:
            broken += 1
            not_found_cids[resolved_cid] += 1
            unified_id = None

        unified_links.append({
            "mention_id": mention_id,
            "source_id": link.get("source_id", ""),
            "unified_id": unified_id,
            "original_canonical_id": link["canonical_id"],
            "resolved_canonical_id": resolved_cid,
            "volume": vol,
            "link_confidence": link.get("link_confidence", 1.0),
            "link_type": link.get("link_type", "exact"),
        })

    print(f"  Total unified links: {len(unified_links)}")
    print(f"  Broken (no unified_id): {broken}")
    if broken > 0 and broken < 20:
        for cid, cnt in not_found_cids.most_common(10):
            print(f"    {cid}: {cnt} links")

    return unified_links, broken


# ═══════════════════════════════════════════════════════
# Phase 5: Build unified relations
# ═══════════════════════════════════════════════════════

def build_unified_relations(mention_to_canonical, canonical_to_unified):
    """Scan all per-source JSONs, extract relation_assertions, remap to unified IDs."""
    print("\n── Building unified relations ──")

    unified_relations = []
    total_relations = 0
    broken_subject = 0
    broken_object = 0
    broken_both = 0

    for vol, cfg in VOLUME_CONFIG.items():
        source_files = sorted(cfg["source_dir"].glob(cfg["source_pattern"]))
        print(f"  {vol}: scanning {len(source_files)} source files...")

        for sf in source_files:
            data = load_json(sf)
            for ra in data.get("relation_assertions", []):
                total_relations += 1
                subj_mid = ra.get("subject_mention_id", "")
                obj_mid = ra.get("object_mention_id", "")

                # Resolve to canonical → unified
                subj_cid = mention_to_canonical.get(subj_mid)
                obj_cid = mention_to_canonical.get(obj_mid)

                subj_uid = canonical_to_unified.get((vol, subj_cid)) if subj_cid else None
                obj_uid = canonical_to_unified.get((vol, obj_cid)) if obj_cid else None

                # Try cross-volume lookup if not found
                if subj_uid is None and subj_cid:
                    for v2 in ["DA", "DL", "BE"]:
                        uid = canonical_to_unified.get((v2, subj_cid))
                        if uid:
                            subj_uid = uid
                            break
                if obj_uid is None and obj_cid:
                    for v2 in ["DA", "DL", "BE"]:
                        uid = canonical_to_unified.get((v2, obj_cid))
                        if uid:
                            obj_uid = uid
                            break

                if subj_uid is None and obj_uid is None:
                    broken_both += 1
                elif subj_uid is None:
                    broken_subject += 1
                elif obj_uid is None:
                    broken_object += 1

                unified_relations.append({
                    "relation_id": ra.get("relation_id", ""),
                    "subject_unified_id": subj_uid,
                    "object_unified_id": obj_uid,
                    "predicate": ra.get("predicate", ""),
                    "subject_mention_id": subj_mid,
                    "object_mention_id": obj_mid,
                    "evidence_text": ra.get("evidence_text", ""),
                    "volume": vol,
                    "source_id": ra.get("source_id", ""),
                    "confidence": ra.get("confidence", 0.9),
                    "negation_flag": bool(ra.get("negation_flag", False)),
                })

        print(f"    {total_relations} relations (cumulative)")

    print(f"\n  Total relations: {len(unified_relations)}")
    print(f"  Broken subject only: {broken_subject}")
    print(f"  Broken object only: {broken_object}")
    print(f"  Broken both: {broken_both}")

    return unified_relations, (broken_subject, broken_object, broken_both)


# ═══════════════════════════════════════════════════════
# Phase 6: Summary & Output
# ═══════════════════════════════════════════════════════

def generate_summary(unified_entities, unified_links, unified_relations, broken_links, broken_rels):
    """Generate statistics summary."""
    print("\n── Generating summary ──")

    type_counts = Counter(e["entity_type"] for e in unified_entities)
    domain_counts = Counter(e["domain_category"] for e in unified_entities)
    volume_coverage = Counter()
    for e in unified_entities:
        for v in e["volumes"]:
            volume_coverage[v] += 1

    total_mentions_all = sum(e["total_mentions"] for e in unified_entities)
    unified_with_valid = sum(1 for l in unified_links if l["unified_id"] is not None)
    rels_with_both = sum(1 for r in unified_relations
                         if r["subject_unified_id"] is not None and r["object_unified_id"] is not None)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "unified_entities": len(unified_entities),
        "by_entity_type": dict(type_counts.most_common()),
        "by_domain_category": dict(domain_counts),
        "volume_coverage": dict(volume_coverage),
        "total_mentions_aggregated": total_mentions_all,
        "unified_links": len(unified_links),
        "unified_links_valid": unified_with_valid,
        "unified_links_broken": broken_links,
        "unified_relations": len(unified_relations),
        "unified_relations_both_resolved": rels_with_both,
        "unified_relations_broken": {
            "subject_only": broken_rels[0],
            "object_only": broken_rels[1],
            "both": broken_rels[2],
        },
    }

    summary_path = REPORT_DIR / "unified_summary.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"  Summary saved to {summary_path}")
    print(f"\n{'='*60}")
    print(f"  UNIFIED GRAPH BUILD COMPLETE")
    print(f"{'='*60}")
    print(f"  Unified entities:  {len(unified_entities)}")
    print(f"    cross_volume:     {domain_counts.get('cross_volume', 0)}")
    print(f"    single_volume:    {domain_counts.get('single_volume', 0)}")
    print(f"  Unified links:     {len(unified_links)} ({unified_with_valid} resolved, {broken_links} broken)")
    print(f"  Unified relations: {len(unified_relations)} ({rels_with_both} fully resolved)")
    print(f"{'='*60}")

    return summary


def verify_release_properties(release):
    """Recompute published properties from the members and final mention links."""
    canonical = {
        row["canonical_id"]: row
        for row in load_jsonl(release / "data/resolution/canonical_entities.jsonl")
    }
    counts = Counter()
    sources = defaultdict(set)
    for link in load_jsonl(release / "data/unified/links_unified.jsonl"):
        key = link["volume"], link["resolved_canonical_id"]
        counts[key] += 1
        sources[key].add(link["source_id"])
    _, rebuilt = build_unified_mapping(
        canonical, {}, {key: (count, len(sources[key])) for key, count in counts.items()},
        groups_path=release / "data/resolution/cross_volume_groups.jsonl",
    )
    published = load_jsonl(release / "data/unified/entities_unified.jsonl")
    by_group = {row["cross_volume_group_id"]: row for row in published}
    if not rebuilt or len(by_group) != len(published) or len(rebuilt) != len(by_group):
        raise ValueError("正式发布包的统一实体和重建分组数量不一致")
    checked = set()
    for row in rebuilt:
        group_id = row["cross_volume_group_id"]
        expected = by_group.get(group_id)
        if expected is None or group_id in checked:
            raise ValueError(f"统一分组缺失或重复：{group_id}")
        if {k: v for k, v in row.items() if k != "unified_id"} != {
            k: v for k, v in expected.items() if k != "entities_unified_id"
        }:
            raise ValueError(f"主实体属性或分组内容不一致：{group_id}")
        checked.add(group_id)
    print(f"已复核 {len(checked):,} 个发布分组及其主实体属性。")


def main():
    print("=" * 60)
    print("  BUILD UNIFIED MAZU KNOWLEDGE GRAPH")
    print("  DA + DL + BE → Unified")
    print("=" * 60)

    # Phase 1
    merge_map = load_merge_maps()

    # Phase 2
    entities, mention_to_canonical, all_links = load_volume_data(merge_map)

    # Phase 2.5：(volume, canonical_id) → (链接数, 去重来源文献数)
    _acc = {}
    for _l in all_links:
        _k = (_l["_volume"], _l["_resolved_canonical_id"])
        _n, _s = _acc.get(_k, (0, set()))
        _acc[_k] = (_n + 1, _s | {_l["source_id"]})
    link_stats = {k: (n, len(s)) for k, (n, s) in _acc.items()}

    # Phase 3
    canonical_to_unified, unified_entities = build_unified_mapping(entities, merge_map, link_stats)

    # Phase 4
    unified_links, broken_links = build_unified_links(
        all_links, mention_to_canonical, canonical_to_unified, entities)

    # Phase 5
    unified_relations, broken_rels = build_unified_relations(
        mention_to_canonical, canonical_to_unified)

    # Phase 6: Write outputs
    print("\n── Writing output files ──")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    # Entities
    ent_path = OUTPUT_DIR / "unified_entities.jsonl"
    with open(ent_path, "w", encoding="utf-8") as f:
        for e in unified_entities:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    print(f"  unified_entities.jsonl: {len(unified_entities)} lines → {ent_path}")

    # Links
    link_path = OUTPUT_DIR / "unified_links.jsonl"
    with open(link_path, "w", encoding="utf-8") as f:
        for l in unified_links:
            f.write(json.dumps(l, ensure_ascii=False) + "\n")
    print(f"  unified_links.jsonl: {len(unified_links)} lines → {link_path}")

    # Relations
    rel_path = OUTPUT_DIR / "unified_relations.jsonl"
    with open(rel_path, "w", encoding="utf-8") as f:
        for r in unified_relations:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"  unified_relations.jsonl: {len(unified_relations)} lines → {rel_path}")

    # Summary
    generate_summary(unified_entities, unified_links, unified_relations, broken_links, broken_rels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-release", type=Path, help="只读核对已解压发布包的主实体属性")
    args = parser.parse_args()
    if args.verify_release:
        verify_release_properties(args.verify_release)
    else:
        main()
