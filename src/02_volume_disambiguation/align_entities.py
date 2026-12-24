#!/usr/bin/env python3
"""
Entity Alignment (Canonical Entity Resolution) for Mazu DA Dataset.

Aligns entity mentions across 194 source documents into canonical entities.
Strategy: single-pass exact NFKC mention_text match (group-by-identical-text).

Usage:
  python align_entities.py [--type-filter Deity,Temple] [--dry-run]
                           [--source-dir DIR] [--output-dir DIR]
"""

import argparse
import json
import os
import sys
import unicodedata
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────────────────
# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

_bootstrap("Align entity mentions")
_env_root = os.environ.get("ALIGN_ROOT")   # 兼容旧用法：直接指定 volume_disambiguation/
ROOT = Path(_env_root).resolve() if _env_root else p('volume_disambiguation')
CONFIG_PATH = ROOT / "config" / "alignment_rules.json"
DEFAULT_SOURCE_DIR = p('extraction.per_source')
DEFAULT_OUTPUT_DIR = ROOT / "data" / "aligned"
REPORTS_DIR = ROOT / "reports" / "alignment"
MANIFEST_PATH = ROOT / "reports" / "canonical_id_manifest.json"

# 默认全量纳入全部来源文献（无排除项）
EXCLUDE_SOURCE_IDS = set()

# ── Config Loading ───────────────────────────────────────────────────────────

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_id_manifest():
    """Load or create the canonical ID counter manifest."""
    if MANIFEST_PATH.exists():
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "counters": {p: 0 for p in ["CP", "CD", "CL", "CE", "CT", "CA", "TM", "CH", "CC", "CO"]},
        "alignment_version": "1.0"
    }


def save_id_manifest(manifest):
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


# ── Data Loading ─────────────────────────────────────────────────────────────

def load_all_sources(source_dir):
    """Load all JSON files from source directory. Returns list of (source_id, data)."""
    sources = []
    pattern = "MAZU_DA_0000_*.json"
    files = sorted(source_dir.glob(pattern))
    for fp in files:
        sid = fp.stem
        if sid in EXCLUDE_SOURCE_IDS:
            print(f"  Excluding {sid}")
            continue
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
        sources.append((data["source_record"]["source_id"], data))
    return sources


def collect_all_mentions(sources):
    """Collect all entity mentions across sources with source_id tracking."""
    mentions = []
    for source_id, data in sources:
        for m in data.get("entity_mentions", []):
            mentions.append({
                "source_id": source_id,
                "mention_id": m["mention_id"],
                "entity_type": m["entity_type"],
                "mention_text": m["mention_text"],
                "normalized_mention_text": m.get("normalized_mention_text", m["mention_text"]),
                "raw_properties": m.get("raw_properties", {}),
                "confidence": m.get("confidence", 0.9),
                "x_source_segment_type": m.get("x_source_segment_type", "historical_text"),
                "note": m.get("note")
            })
    return mentions


# ── Normalization Utilities ──────────────────────────────────────────────────

def nfkc(s):
    """NFKC normalize a string."""
    return unicodedata.normalize("NFKC", s.strip())

def normalize_ws(s):
    """NFKC + 去空格换行."""
    return nfkc(s).replace('\n','').replace('\r','').replace(' ','').replace('　','')

# 繁简转换映射表
_simp2trad = {'妈':'媽','宫':'宮','庙':'廟','龙':'龍','凤':'鳳','关':'關','圣':'聖',
              '灵':'靈','显':'顯','济':'濟','护':'護','国':'國','广':'廣','台':'臺',
              '湾':'灣','门':'門','万':'萬','岁':'歲','宁':'寧','东':'東','长':'長',
              '开':'開','为':'為','当':'當','厦':'廈','苏':'蘇','贵':'貴','云':'雲'}
_trad2simp = {v:k for k,v in _simp2trad.items()}

def to_simplified(s):
    return ''.join(_trad2simp.get(c,c) for c in s)

def to_traditional(s):
    return ''.join(_simp2trad.get(c,c) for c in s)


# ── Canonical Property Mapping ──────────────────────────────────────────────

def build_canonical_properties(cluster_mentions, entity_type):
    """Merge raw_properties from a cluster into canonical properties per schema."""
    PROP_KEY_MAP = {
        "Person":        {"dynasty_or_era": None, "role_or_title_list": "role_or_title_raw"},
        "Deity":         {"deity_class": None, "honorific_title_list": "honorific_title_raw"},
        "Location":      {"location_type": None, "hierarchy_raw": "hierarchy_raw",
                          "historical_name_list": None},
        "Event":         {"event_type": "event_type_raw", "description": None},
        "Artifact":      {"artifact_type": "artifact_type_raw", "author_raw": "author_raw"},
        "Temple":        {"temple_type": "temple_type_raw", "deity_raw": "deity_raw",
                          "location_raw": "location_raw", "historical_name_list": None},
        "HonorificTitle":{"title_text": "title_raw", "issuer_raw": "issuer_raw"},
        "Concept":       {"name_raw": "name_raw", "category_raw": "category_raw"},
        "Organization":  {"org_type": "org_type_raw"},
        "Time":          {}
    }
    merged = {}
    key_map = PROP_KEY_MAP.get(entity_type, {})
    for canonical_key, raw_key in key_map.items():
        if raw_key is None:
            merged[canonical_key] = None
        else:
            found = None
            for m in cluster_mentions:
                rp = m.get("raw_properties", {})
                val = rp.get(raw_key)
                if val and str(val).strip():
                    found = val
                    break
            merged[canonical_key] = found if found else None
    return merged


# ── Pass 1 (only): Fuzzy NFKC + 去空格换行 + 繁简转换 ──────────────────────

def pass_fuzzy_match(mentions, entity_type, config):
    """Group mentions by fuzzy NFKC-normalized mention_text.
    Multiple passes: NFKC exact → whitespace → simplified → traditional.
    No alias matching (that's Phase 1).
    Returns: dict mapping (entity_type, normalized_text) -> list of mention dicts."""
    groups = defaultdict(list)
    mentions.sort(key=lambda m: m.get('mention_id',''))
    for m in mentions:
        text = m["mention_text"]
        # 4-pass fuzzy matching (no alias)
        keys = [
            (entity_type, nfkc(text)),
            (entity_type, normalize_ws(text)),
            (entity_type, normalize_ws(to_simplified(text))),
            (entity_type, normalize_ws(to_traditional(text))),
        ]
        matched = False
        for k in keys:
            if k in groups:
                groups[k].append(m)
                matched = True
                break
        if not matched:
            groups[keys[0]].append(m)
    return groups  # all groups, including singletons


# ── Canonical Entity & Link Generation ──────────────────────────────────────

def generate_canonical_entity(cluster_mentions, entity_type, manifest, config):
    """Generate a canonical entity from a cluster of mentions."""
    prefix = config["canonical_prefix_map"][entity_type]
    manifest["counters"][prefix] += 1
    seq = manifest["counters"][prefix]
    canonical_id = f"{prefix}_MAZU_{seq:04d}"

    texts = [m["mention_text"] for m in cluster_mentions]
    text_counts = Counter(texts)
    primary_name = text_counts.most_common(1)[0][0]

    aliases = sorted(set(texts) - {primary_name}) if len(set(texts)) > 1 else None
    source_ids = set(m["source_id"] for m in cluster_mentions)
    merged_props = build_canonical_properties(cluster_mentions, entity_type)

    canonical_entity = {
        "canonical_id": canonical_id,
        "entity_type": entity_type,
        "primary_name": primary_name,
        "alias_list": aliases,
        "canonical_properties": merged_props,
        "authority_ids": None,
        "source_evidence_count": len(cluster_mentions),
        "source_count": len(source_ids),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "creator_id": "entity_alignment_stage",
        "validator_id": None,
        "validation_status": "machine_only",
        "note": None
    }
    return canonical_id, canonical_entity


def generate_canonical_link(mention, canonical_id, link_type_label, evidence_text, config):
    """Generate a canonical link record for a mention."""
    link = {
        "mention_id": mention["mention_id"],
        "source_id": mention["source_id"],
        "canonical_id": canonical_id,
        "link_type": "exact",
        "link_confidence": 1.0 if link_type_label == "singleton" else 0.98,
        "created_by": "Rule",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "creator_id": "entity_alignment_stage",
        "validation_status": "machine_only",
        "note": evidence_text if evidence_text else f"{link_type_label} match"
    }
    return link


# ── Output ───────────────────────────────────────────────────────────────────

def write_aligned_sources(sources, per_source_links, per_source_entities, mention_to_canonical, output_dir):
    """Write updated per-source JSON files. Updates each entity_mention with
    x_canonical_id and x_canonical_status='reconciled'."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for source_id, data in sources:
        out_path = output_dir / f"{source_id}.json"
        data["canonical_entities"] = list(per_source_entities.get(source_id, {}).values())
        data["canonical_links"] = per_source_links.get(source_id, [])

        # Update each entity_mention with its canonical mapping
        for m in data.get("entity_mentions", []):
            cid = mention_to_canonical.get(m["mention_id"])
            if cid:
                m["x_canonical_status"] = "reconciled"
                m["x_canonical_id"] = cid

        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"  Wrote {len(sources)} aligned source files to {output_dir}")


def write_global_jsonl(per_source_entities, per_source_links, output_dir):
    """Write global canonical_entities.jsonl and canonical_links.jsonl."""
    global_dir = output_dir / "global"
    global_dir.mkdir(parents=True, exist_ok=True)

    seen_cids = set()
    with open(global_dir / "canonical_entities.jsonl", "w", encoding="utf-8") as fe:
        for src_id, entities in per_source_entities.items():
            for cid, entity in entities.items():
                if cid not in seen_cids:
                    fe.write(json.dumps(entity, ensure_ascii=False) + "\n")
                    seen_cids.add(cid)

    total_links = 0
    with open(global_dir / "canonical_links.jsonl", "w", encoding="utf-8") as fl:
        for src_id, links in per_source_links.items():
            for link in links:
                fl.write(json.dumps(link, ensure_ascii=False) + "\n")
                total_links += 1

    print(f"  Wrote {len(seen_cids)} canonical entities and {total_links} links to {global_dir}")


def write_review_report(alignment_results, output_dir):
    """Write human-reviewable alignment reports."""
    report_dir = output_dir / "review"
    report_dir.mkdir(parents=True, exist_ok=True)

    for result in alignment_results:
        entity_type = result["entity_type"]
        out_path = report_dir / f"alignment_review_{entity_type}.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

    summary = {
        "total_types_processed": len(alignment_results),
        "total_canonical_entities": sum(r["total_canonical"] for r in alignment_results),
        "total_mentions_aligned": sum(r["total_mentions"] for r in alignment_results),
        "by_type": {
            r["entity_type"]: {
                "total_mentions": r["total_mentions"],
                "canonical_entities": r["total_canonical"],
                "reduction_ratio": round(1 - r["total_canonical"] / max(r["total_mentions"], 1), 3),
                "pass_breakdown": r["pass_breakdown"],
            }
            for r in alignment_results
        }
    }
    with open(report_dir / "alignment_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"\n=== Alignment Summary ===")
    for etype, info in summary["by_type"].items():
        print(f"  {etype:20s}: {info['total_mentions']:5d} mentions -> {info['canonical_entities']:5d} canonical "
              f"(reduction {info['reduction_ratio']:.1%})")
    print(f"  {'TOTAL':20s}: {summary['total_mentions_aligned']:5d} mentions -> {summary['total_canonical_entities']:5d} canonical")
    print(f"  Review reports: {report_dir}")


# ── Main Alignment Pipeline ──────────────────────────────────────────────────

def run_alignment(sources, type_filter=None, dry_run=False):
    """Run the entity alignment pipeline (fuzzy NFKC match with 4 passes)."""
    config = load_config()
    manifest = load_id_manifest()

    all_mentions = collect_all_mentions(sources)

    mentions_by_type = defaultdict(list)
    for m in all_mentions:
        mentions_by_type[m["entity_type"]].append(m)

    type_order = config.get("type_processing_order", [])
    if type_filter:
        filter_set = set(type_filter)
        type_order = [t for t in type_order if t in filter_set]

    pass_breakdown = defaultdict(lambda: defaultdict(int))

    per_source_entities = defaultdict(dict)
    per_source_links = defaultdict(list)
    mention_to_canonical = {}
    cid_to_entity = {}
    alignment_results = []

    for entity_type in type_order:
        ment_list = mentions_by_type.get(entity_type, [])
        if not ment_list:
            print(f"  {entity_type}: 0 mentions, skipping")
            continue

        print(f"\n{'='*60}")
        print(f"  Processing: {entity_type} ({len(ment_list)} mentions)")
        print(f"{'='*60}")

        # Single pass: fuzzy NFKC match (4 passes, no alias)
        groups = pass_fuzzy_match(ment_list, entity_type, config)
        for key, group in groups.items():
            cid, entity = generate_canonical_entity(group, entity_type, manifest, config)
            cid_to_entity[cid] = entity
            if len(group) > 1:
                pass_breakdown[entity_type]["exact"] += len(group) - 1
            for m in group:
                is_singleton = len(group) == 1
                label = "singleton" if is_singleton else "exact"
                note = (f"Exact mention_text match: '{m['mention_text']}'"
                        if not is_singleton else "No match found — singleton canonical entity")
                link = generate_canonical_link(m, cid, label, note, config)
                src = m["source_id"]
                per_source_entities[src][cid] = entity
                per_source_links[src].append(link)
                mention_to_canonical[m["mention_id"]] = cid

        # Statistics
        total_canonical_for_type = sum(1 for cid, e in cid_to_entity.items() if e["entity_type"] == entity_type)
        total_mentions_for_type = len(ment_list)
        reduction = 1 - total_canonical_for_type / max(total_mentions_for_type, 1)

        print(f"  -> {total_mentions_for_type} mentions -> {total_canonical_for_type} canonical "
              f"(reduction {reduction:.1%})")

        alignment_results.append({
            "entity_type": entity_type,
            "total_mentions": total_mentions_for_type,
            "total_canonical": total_canonical_for_type,
            "reduction_ratio": round(reduction, 4),
            "pass_breakdown": dict(pass_breakdown.get(entity_type, {})),
            "clusters": []
        })

    # ── Save manifest ──
    if not dry_run:
        save_id_manifest(manifest)

    # Populate per_source_entities for all canonical IDs referenced in links
    for src_id, links in per_source_links.items():
        for link in links:
            cid = link["canonical_id"]
            if cid and cid in cid_to_entity:
                per_source_entities[src_id][cid] = cid_to_entity[cid]

    return per_source_entities, per_source_links, mention_to_canonical, alignment_results


def main():
    parser = argparse.ArgumentParser(description="Entity Alignment for Mazu DA Dataset")
    parser.add_argument("--type-filter", type=str, default=None,
                        help="Comma-separated entity types to process")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report only, don't write output files")
    parser.add_argument("--source-dir", type=str, default=str(DEFAULT_SOURCE_DIR),
                        help="Directory containing per-source JSON files")
    parser.add_argument("--output-dir", type=str, default=str(DEFAULT_OUTPUT_DIR),
                        help="Output directory for aligned data")
    args = parser.parse_args()

    source_dir = Path(args.source_dir)
    output_dir = Path(args.output_dir)
    type_filter = [t.strip() for t in args.type_filter.split(",")] if args.type_filter else None

    print(f"Entity Alignment Pipeline (exact NFKC match only)")
    print(f"  Source:   {source_dir}")
    print(f"  Output:   {output_dir}")
    print(f"  Dry run:  {args.dry_run}")
    if type_filter:
        print(f"  Types:    {type_filter}")

    print(f"\nLoading source files from {source_dir}...")
    sources = load_all_sources(source_dir)
    print(f"  Loaded {len(sources)} source files")

    all_mentions = collect_all_mentions(sources)
    print(f"  Total entity mentions: {len(all_mentions)}")

    type_counts = Counter(m["entity_type"] for m in all_mentions)
    print(f"  By type:")
    for etype, count in type_counts.most_common():
        print(f"    {etype:20s}: {count}")

    per_source_entities, per_source_links, mention_to_canonical, alignment_results = run_alignment(
        sources, type_filter=type_filter, dry_run=args.dry_run)

    if args.dry_run:
        print(f"\n{'='*60}")
        print(f"  DRY RUN — no files written")
        print(f"{'='*60}")
    else:
        print(f"\n{'='*60}")
        print(f"  Writing output files")
        print(f"{'='*60}")
        write_aligned_sources(sources, per_source_links, per_source_entities, mention_to_canonical, output_dir)
        write_global_jsonl(per_source_entities, per_source_links, output_dir)

    write_review_report(alignment_results, REPORTS_DIR)
    print(f"\nDone.")


if __name__ == "__main__":
    main()
