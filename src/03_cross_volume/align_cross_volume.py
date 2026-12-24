#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cross-Volume Entity Alignment (Phase 0) for DA/DL/BE.

Loads three volume-level canonical_entities.jsonl, groups by entity_type +
NFKC(primary_name), also matches alias_list for cross-name linking.
Outputs initial cross_volume_groups.jsonl (pre-disambiguation).

Usage:
  python align_cross_volume.py [--dry-run]
"""

import json
import os
import sys
import unicodedata
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path

# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

_bootstrap("Align entities across volumes")
ROOT = p('cross_volume')
# 配置内的相对路径一律相对本阶段目录解析
CONFIG_PATH = ROOT / "config" / "cross_volume_config.json"
OUTPUT_DIR = ROOT / "data" / "aligned" / "global"
REPORTS_DIR = ROOT / "reports" / "alignment"

# ── Utilities ──────────────────────────────────────────────────────────────────

def read_jsonl(path: Path):
    if not path.exists():
        return []
    results = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                results.append(json.loads(line))
    return results

def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def nfkc(s):
    return unicodedata.normalize("NFKC", s.strip())

def normalize_name(s):
    """NFKC + strip whitespace/newlines."""
    s = nfkc(s)
    s = s.replace("\n", "").replace("\r", "").replace(" ", "").replace("　", "")
    return s

# ── Data Loading ───────────────────────────────────────────────────────────────

def load_volume_entities(config):
    """Load canonical entities from all three volumes, tag with volume label."""
    all_entities = []
    volume_stats = {}

    for vol_key in ["DA", "DL", "BE"]:
        vol_cfg = config["volumes"][vol_key]
        rel_path = vol_cfg["canonical_entities"]
        path = ROOT / rel_path
        entities = read_jsonl(path)
        for e in entities:
            e["_volume"] = vol_key
            e["_volume_label"] = vol_cfg["label"]
        all_entities.extend(entities)
        volume_stats[vol_key] = {
            "path": str(path),
            "count": len(entities),
            "expected": vol_cfg.get("entity_count", 0)
        }
        print(f"  {vol_key} ({vol_cfg['label']}): {len(entities)} entities"
              f" (expected ~{vol_cfg.get('entity_count', '?')})")

    print(f"  Total loaded: {len(all_entities)}")
    return all_entities, volume_stats


# ── Phase 0: Initial Grouping ──────────────────────────────────────────────────

def build_initial_groups(entities, config):
    """Group canonical entities by entity_type + NFKC(primary_name).

    Also builds an alias_index to find cross-name matches for Phase 3.
    """
    # Group by (entity_type, normalized_primary_name)
    groups = defaultdict(list)
    singleton_count = 0
    multi_volume_count = 0
    multi_entity_count = 0

    for e in entities:
        etype = e["entity_type"]
        pname = normalize_name(e["primary_name"])
        key = (etype, pname)
        groups[key].append(e)

    # Classify groups
    group_list = []
    stats_by_type = defaultdict(lambda: {"groups": 0, "entities": 0, "multi_volume": 0})

    for (etype, pname), members in groups.items():
        volumes = set(m["_volume"] for m in members)
        is_multi_volume = len(volumes) >= 2

        group = {
            "group_id": f"XVG_{etype[:2]}_{len(group_list)+1:05d}",
            "entity_type": etype,
            "primary_name": pname,
            "display_names": sorted(set(m["primary_name"] for m in members)),
            "volume_entities": [
                {
                    "canonical_id": m["canonical_id"],
                    "volume": m["_volume"],
                    "primary_name": m["primary_name"],
                    "alias_list": m.get("alias_list"),
                    "source_evidence_count": m.get("source_evidence_count", 0),
                    "source_count": m.get("source_count", 0),
                }
                for m in members
            ],
            "volumes": sorted(volumes),
            "total_entities": len(members),
            "is_multi_volume": is_multi_volume,
            "total_mentions": sum(m.get("source_evidence_count", 0) for m in members),
            "status": "pending"
        }
        group_list.append(group)

        stats_by_type[etype]["groups"] += 1
        stats_by_type[etype]["entities"] += len(members)
        if is_multi_volume:
            stats_by_type[etype]["multi_volume"] += 1
            multi_volume_count += 1
        if len(members) >= 2:
            multi_entity_count += 1
        else:
            singleton_count += 1

    # Sort groups: multi-volume first, then by entity count desc
    group_list.sort(key=lambda g: (-g["is_multi_volume"], -g["total_entities"]))

    return group_list, stats_by_type, {
        "total_groups": len(group_list),
        "total_entities": len(entities),
        "singleton_groups": singleton_count,
        "multi_entity_groups": multi_entity_count,
        "multi_volume_groups": multi_volume_count,
    }


# ── Output ─────────────────────────────────────────────────────────────────────

def write_groups(group_list, dry_run=False):
    if dry_run:
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / "cross_volume_groups_initial.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        for g in group_list:
            f.write(json.dumps(g, ensure_ascii=False) + "\n")
    print(f"\n  Wrote {len(group_list)} groups to {path}")


def write_report(group_list, stats_by_type, summary, volume_stats, dry_run=False):
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "20260617",
        "phase": "cross_volume_alignment_v0",
        "volumes_loaded": volume_stats,
        "summary": summary,
        "by_entity_type": {
            etype: {
                "groups": s["groups"],
                "entities": s["entities"],
                "multi_volume_groups": s["multi_volume"],
                "avg_entities_per_group": round(s["entities"] / max(s["groups"], 1), 2),
            }
            for etype, s in sorted(stats_by_type.items())
        },
    }

    if not dry_run:
        path = REPORTS_DIR / "cross_volume_alignment_report.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"  Report: {path}")

    # Print summary
    print(f"\n{'='*60}")
    print(f"  Cross-Volume Alignment Summary (Phase 0)")
    print(f"{'='*60}")
    print(f"  Input entities:  {summary['total_entities']}")
    print(f"  Initial groups:  {summary['total_groups']}")
    print(f"  Singleton groups: {summary['singleton_groups']} (single-entity, no disambiguation needed)")
    print(f"  Multi-entity:    {summary['multi_entity_groups']} (need disambiguation)")
    print(f"  Multi-volume:    {summary['multi_volume_groups']} (cross-volume candidates)")
    print(f"")
    print(f"  By type:")
    for etype, s in sorted(stats_by_type.items()):
        print(f"    {etype:20s}: {s['groups']:5d} groups, {s['entities']:5d} entities, "
              f"{s['multi_volume']:4d} cross-volume")

    return report


# ── Main ────────────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Cross-Volume Entity Alignment (DA/DL/BE)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    config = read_json(CONFIG_PATH)

    print(f"Cross-Volume Entity Alignment (Phase 0)")
    print(f"  Config: {CONFIG_PATH}")
    print(f"  Dry run: {args.dry_run}")
    print(f"\nLoading volume canonical entities...")

    entities, volume_stats = load_volume_entities(config)

    print(f"\nBuilding initial cross-volume groups...")
    group_list, stats_by_type, summary = build_initial_groups(entities, config)

    print(f"\nWriting output...")
    write_groups(group_list, dry_run=args.dry_run)
    write_report(group_list, stats_by_type, summary, volume_stats, dry_run=args.dry_run)

    # Quick disambiguation candidate count
    multi_vol = [g for g in group_list if g["is_multi_volume"]]
    same_name_candidates = [g for g in multi_vol
                            if g["entity_type"] in config["same_name_types"]]
    diff_name_types = config["diff_name_types"]
    diff_name_groups = [g for g in group_list
                        if g["entity_type"] in diff_name_types and g["total_entities"] >= 2]

    print(f"\n  Disambiguation preview:")
    print(f"    Phase 2 same-name (multi-volume Temple/Person): {len(same_name_candidates)} groups")
    print(f"    Phase 3 diff-name candidate types: {len(diff_name_groups)} multi-entity groups")

    print(f"\nDone.")


if __name__ == "__main__":
    main()
