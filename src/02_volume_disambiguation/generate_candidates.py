#!/usr/bin/env python3
"""
实体消歧候选对生成 — Deity / Temple / Location

功能：
  1. 从 canonical_entities.jsonl 读取已有规范实体（Deity/Temple/Location）
  2. 加载 disambiguation_rules.json 别名规则词典
  3. 应用多种匹配策略生成候选对
  4. 输出人工审核文档（不执行任何合并）

输出：
  reports/disambiguation/candidate_pairs.jsonl    — 候选对（每对一条记录）
  reports/disambiguation/disambiguation_report.json — 统计摘要

使用：
  python generate_candidates.py
  python generate_candidates.py --dry-run
  python generate_candidates.py --type-filter Deity,Temple
"""

import json
import os
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from difflib import SequenceMatcher

# ── Paths ────────────────────────────────────────────────────────────────────
# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

_bootstrap("Generate volume resolution candidates")
ROOT = p('volume_disambiguation')
CANONICAL_PATH = ROOT / "data" / "aligned_full" / "global" / "canonical_entities.jsonl"
RULES_PATH = ROOT / "config" / "disambiguation_rules.json"
OUTPUT_DIR = ROOT / "reports" / "disambiguation"


# ── Utilities ────────────────────────────────────────────────────────────────

def nfkc(s):
    return unicodedata.normalize("NFKC", s.strip())


def normalize_name(s):
    """归一化名称：NFKC + 去换行 + 去空格 + 繁简转换（简→繁）。"""
    s = nfkc(s)
    s = s.replace("\n", "").replace("\r", "").replace(" ", "").replace("　", "")
    # 简单繁→繁转换（保持繁体为主，但部分简体字也映射）
    simp_to_trad = {
        "庙": "廟", "宫": "宮", "后": "後",
        "妈": "媽", "爷": "爺", "将": "將",
        "军": "軍", "龙": "龍", "风": "風",
        "灵": "靈", "济": "濟", "护": "護",
        "国": "國", "广": "廣", "应": "應",
        "圣": "聖", "纯": "純", "顺": "順",
        "尔": "爾", "铁": "鐵", "丝": "絲",
        "头": "頭", "关": "關", "庙": "廟",
        "台": "臺", "湾": "灣", "厦": "廈",
        "苏": "蘇", "宁": "寧", "县": "縣",
        "浙": "浙", "汇": "匯", "处": "處",
        "庄": "莊", "阳": "陽", "阴": "陰",
        "卫": "衛", "丽": "麗", "盐": "鹽",
        "沟": "溝", "坝": "壩", "桥": "橋",
        "门": "門", "宝": "寶", "冈": "岡",
        "湾": "灣", "滨": "濱",
    }
    result = []
    for ch in s:
        result.append(simp_to_trad.get(ch, ch))
    return "".join(result)


def string_similarity(a, b):
    """字符级相似度 (0~1)。"""
    return SequenceMatcher(None, a, b).ratio()


def substring_overlap_ratio(a, b):
    """较短字符串中，字符在较长字符串中出现的比例。"""
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if not shorter:
        return 0.0
    matched = sum(1 for ch in shorter if ch in longer)
    return matched / len(shorter)


# ── Data Loading ─────────────────────────────────────────────────────────────

def load_canonical_entities():
    """加载规范实体，按类型分组。"""
    from split_parent_guard import retired_entities
    retired = retired_entities([], ROOT / "reports" / "disambiguation")
    entities_by_type = defaultdict(list)
    if not CANONICAL_PATH.exists():
        print(f"[ERROR] Canonical file not found: {CANONICAL_PATH}")
        sys.exit(1)
    with open(CANONICAL_PATH, "r", encoding="utf-8") as f:
        for line in f:
            obj = json.loads(line)
            if obj.get("deprecated") or obj["canonical_id"] in retired: continue
            entities_by_type[obj["entity_type"]].append(obj)
    return entities_by_type


def load_rules():
    """加载消歧规则。"""
    if not RULES_PATH.exists():
        print(f"[ERROR] Rules file not found: {RULES_PATH}")
        sys.exit(1)
    with open(RULES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# ── Matching Strategies ──────────────────────────────────────────────────────

class CandidateGenerator:
    """候选对生成器。每种策略产出 (entity_a, entity_b, method, confidence, reasoning)。"""

    def __init__(self, rules):
        self.rules = rules
        self._build_index()

    def _build_index(self):
        """为别名查找建立快速索引。"""
        # 为每种类型建立 name → entity 的映射
        self.name_to_entity = defaultdict(dict)

        # 别名映射：alias_name → canonical_name
        self.alias_map = defaultdict(dict)
        for etype in ["deity", "location"]:
            for entry in self.rules.get(etype, {}).get("known_aliases", []):
                canon = entry["canonical_name"]
                for alias in entry.get("aliases", []):
                    self.alias_map[etype][normalize_name(alias)] = normalize_name(canon)

    def set_entities(self, entity_type, entities):
        """设置当前处理的实体列表。"""
        self.entity_type = entity_type
        self.entities = entities
        self.etype_key = entity_type.lower()  # "Deity" → "deity"

        # 构建 name → entity 索引
        self.name_idx = {}
        self.norm_idx = defaultdict(list)  # normalized_name → [entities]
        for e in entities:
            name = e["primary_name"]
            nname = normalize_name(name)
            self.name_idx[name] = e
            self.norm_idx[nname].append(e)

    def generate_all(self):
        """运行所有匹配策略，返回候选对列表（去重）。"""
        candidates = []
        seen_pairs = set()

        def add_pair(ea, eb, method, confidence, reasoning, rule_name):
            """添加候选对，确保 (A,B) 和 (B,A) 不重复。"""
            aid = ea["canonical_id"]
            bid = eb["canonical_id"]
            if aid == bid:
                return
            key = (aid, bid) if aid < bid else (bid, aid)
            if key in seen_pairs:
                return
            seen_pairs.add(key)
            candidates.append({
                "pair_id": f"DIS_{self.etype_key.upper()}_{len(candidates)+1:04d}",
                "entity_type": self.entity_type,
                "entity_a_id": aid,
                "entity_a_name": ea["primary_name"],
                "entity_a_freq": ea["source_evidence_count"],
                "entity_b_id": bid,
                "entity_b_name": eb["primary_name"],
                "entity_b_freq": eb["source_evidence_count"],
                "match_method": method,
                "rule_name": rule_name,
                "confidence": confidence,
                "reasoning": reasoning,
                "review_status": "pending"
            })

        # ── 策略1: 别名词典匹配 ──
        self._match_alias_dict(add_pair)

        # ── 策略2: 包含关系匹配（名称包含） ──
        self._match_containment(add_pair)

        # ── 策略3: 换行符/空格差异归一化匹配 ──
        self._match_linebreak_variants(add_pair)

        # ── 策略4: 字符串相似度（仅低置信提示） ──
        self._match_similarity(add_pair)

        # ── 策略5: Temple-specific 已知别名 ──
        if self.etype_key == "temple":
            self._match_temple_aliases(add_pair)

        # 重排 pair_id
        for i, c in enumerate(candidates):
            c["pair_id"] = f"DIS_{self.etype_key.upper()}_{i+1:04d}"

        return candidates

    # ── 策略实现 ──

    def _match_alias_dict(self, add_pair):
        """别名词典匹配：如果实体A的primary_name在别名词典中是实体B的别名，则配对。"""
        alias_cfg = self.rules.get(self.etype_key, {}).get("known_aliases", [])
        if not alias_cfg:
            return

        for entry in alias_cfg:
            canon_name = normalize_name(entry["canonical_name"])
            canon_entities = self.norm_idx.get(canon_name, [])
            if not canon_entities:
                continue
            alias_names = [normalize_name(a) for a in entry.get("aliases", [])]
            for alias_norm in alias_names:
                alias_entities = self.norm_idx.get(alias_norm, [])
                for ce in canon_entities:
                    for ae in alias_entities:
                        add_pair(
                            ce, ae,
                            method="alias_dict",
                            confidence=0.90,
                            reasoning=f"别名规则：\"{ce['primary_name']}\" 的别名包含 \"{ae['primary_name']}\"。{entry.get('note', '')}",
                            rule_name=entry.get("note", "known_alias")
                        )

    def _match_containment(self, add_pair):
        """包含关系匹配：实体A的名称包含实体B的名称（且B不是单字或通用词）。"""
        skip_chars = {"神", "廟", "宫", "宮", "天", "妃", "后", "媽"}
        entities_by_len = sorted(self.entities, key=lambda e: -len(e["primary_name"]))

        for i, ea in enumerate(entities_by_len):
            name_a = normalize_name(ea["primary_name"])
            if len(name_a) < 3:
                continue
            for j, eb in enumerate(entities_by_len):
                if i == j:
                    continue
                name_b = normalize_name(eb["primary_name"])
                if len(name_b) < 2:
                    continue
                # B是单字或通用神祀词则跳过
                if len(name_b) == 1 and name_b in skip_chars:
                    continue
                if name_b in name_a and name_a != name_b:
                    add_pair(
                        ea, eb,
                        method="containment",
                        confidence=0.60,
                        reasoning=f"名称包含关系：\"{name_a}\" 包含 \"{name_b}\"",
                        rule_name="name_containment"
                    )

    def _match_linebreak_variants(self, add_pair):
        """换行符/空格差异导致的变体匹配。"""
        # 对每个实体，去掉换行/空格后再与其他实体比较
        cleaned = {}
        for e in self.entities:
            cleaned[e["canonical_id"]] = normalize_name(e["primary_name"])

        eids = list(cleaned.keys())
        for i in range(len(eids)):
            for j in range(i+1, len(eids)):
                if cleaned[eids[i]] == cleaned[eids[j]]:
                    # 查找原始名称以确认是否是换行差异
                    ei = self.name_idx.get(...)  # 需要查找
                    continue

        # 更简单的方法：直接比较每对实体
        entities_list = list(self.entities)
        for i in range(len(entities_list)):
            for j in range(i+1, len(entities_list)):
                ea = entities_list[i]
                eb = entities_list[j]
                na = normalize_name(ea["primary_name"])
                nb = normalize_name(eb["primary_name"])
                if na == nb:
                    add_pair(
                        ea, eb,
                        method="linebreak_normalized",
                        confidence=0.95,
                        reasoning=f"归一化后名称相同：\"{ea['primary_name']}\" → \"{na}\" = \"{eb['primary_name']}\" → \"{nb}\"",
                        rule_name="linebreak_variant"
                    )

    def _match_similarity(self, add_pair):
        """字符串相似度匹配（仅作为低置信提示，用于发现未知别名）。"""
        entities_list = list(self.entities)
        for i in range(len(entities_list)):
            for j in range(i+1, len(entities_list)):
                ea = entities_list[i]
                eb = entities_list[j]
                na = normalize_name(ea["primary_name"])
                nb = normalize_name(eb["primary_name"])
                if na == nb or len(na) < 2 or len(nb) < 2:
                    continue
                # 别名匹配和包含匹配通常已覆盖，这里只找剩余的高相似对
                sim = string_similarity(na, nb)
                if sim >= 0.75:
                    add_pair(
                        ea, eb,
                        method="similarity",
                        confidence=0.40,
                        reasoning=f"字符串相似度 {sim:.0%}：\"{ea['primary_name']}\" ↔ \"{eb['primary_name']}\"",
                        rule_name="string_similarity"
                    )

    def _match_temple_aliases(self, add_pair):
        """Temple-specific：已知的同一庙宇别名。"""
        temple_aliases = self.rules.get("temple", {}).get("specific_temple_aliases", [])
        for entry in temple_aliases:
            canon_name = normalize_name(entry["canonical_name"])
            canon_entities = self.norm_idx.get(canon_name, [])
            if not canon_entities:
                continue
            for alias_raw in entry.get("aliases", []):
                alias_norm = normalize_name(alias_raw)
                alias_entities = self.norm_idx.get(alias_norm, [])
                for ce in canon_entities:
                    for ae in alias_entities:
                        add_pair(
                            ce, ae,
                            method="temple_alias",
                            confidence=0.85,
                            reasoning=f"庙宇别名规则：\"{ce['primary_name']}\" = \"{ae['primary_name']}\"。{entry.get('note', '')}",
                            rule_name="temple_specific_alias"
                        )


# ── Output ────────────────────────────────────────────────────────────────────

def write_candidates(etype_candidates, output_dir):
    """写入候选对 JSONL 和统计报告。"""
    output_dir.mkdir(parents=True, exist_ok=True)

    stats = {}
    for etype in ["Deity", "Temple", "Location"]:
        candidates = etype_candidates.get(etype, [])
        method_stats = defaultdict(int)
        confidence_stats = defaultdict(int)
        for c in candidates:
            method_stats[c["match_method"]] += 1
            conf_key = "high" if c["confidence"] >= 0.85 else ("medium" if c["confidence"] >= 0.60 else "low")
            confidence_stats[conf_key] += 1

        stats[etype] = {
            "total_candidates": len(candidates),
            "total_entities": len(
                set(c["entity_a_id"] for c in candidates).union(
                    set(c["entity_b_id"] for c in candidates))
            ) if candidates else 0,
            "by_method": dict(method_stats),
            "by_confidence": dict(confidence_stats)
        }

    # 写入 JSONL (全部类型合并)
    jsonl_path = output_dir / "candidate_pairs.jsonl"
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for etype in ["Deity", "Temple", "Location"]:
            for c in etype_candidates.get(etype, []):
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"  Wrote {sum(len(v) for v in etype_candidates.values())} candidate pairs to {jsonl_path}")

    # 写入统计报告
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "2.0",
        "note": "所有候选对均为 pending 状态，需人工审核后确认",
        "total_candidates": sum(s["total_candidates"] for s in stats.values()),
        "by_type": stats
    }
    report_path = output_dir / "disambiguation_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"  Wrote disambiguation report to {report_path}")

    # 打印摘要
    print(f"\n{'='*60}")
    print(f"  候选对生成摘要")
    print(f"{'='*60}")
    for etype in ["Deity", "Temple", "Location"]:
        s = stats[etype]
        print(f"  {etype:12s}: {s['total_candidates']:4d} 候选对 ({s['total_entities']:4d} 实体参与)")
        for method, count in s["by_method"].items():
            print(f"    - {method:25s}: {count}")
    print(f"\n  总候选对: {report['total_candidates']}")
    print(f"  输出目录: {output_dir}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="实体消歧候选对生成")
    parser.add_argument("--dry-run", action="store_true", help="仅报告，不写文件")
    parser.add_argument("--type-filter", type=str, default=None,
                        help="逗号分隔的实体类型（Deity,Temple,Location）")
    args = parser.parse_args()

    type_filter = [t.strip() for t in args.type_filter.split(",")] if args.type_filter else ["Deity", "Temple", "Location"]
    valid_types = {"Deity", "Temple", "Location"}

    print(f"实体消歧候选对生成")
    print(f"  类型: {', '.join(type_filter)}")
    print(f"  Dry run: {args.dry_run}")

    # 加载数据
    print(f"\n加载规范实体...")
    entities_by_type = load_canonical_entities()
    for etype in type_filter:
        print(f"  {etype}: {len(entities_by_type.get(etype, []))} 实体")

    print(f"加载消歧规则...")
    rules = load_rules()
    print(f"  Deity known_aliases: {len(rules.get('deity', {}).get('known_aliases', []))}")
    print(f"  Temple known_aliases: {len(rules.get('temple', {}).get('specific_temple_aliases', []))}")
    print(f"  Location known_aliases: {len(rules.get('location', {}).get('known_aliases', []))}")

    # 对各类型生成候选对
    generator = CandidateGenerator(rules)
    etype_candidates = {}

    for etype in type_filter:
        entities = entities_by_type.get(etype, [])
        if not entities:
            print(f"\n[SKIP] {etype}: 无实体")
            continue

        print(f"\n{'='*60}")
        print(f"  处理: {etype} ({len(entities)} 实体)")
        print(f"{'='*60}")
        generator.set_entities(etype, entities)
        candidates = generator.generate_all()
        etype_candidates[etype] = candidates
        print(f"  生成 {len(candidates)} 个候选对")

    # 输出
    if not args.dry_run:
        print(f"\n{'='*60}")
        print(f"  写入输出")
        print(f"{'='*60}")
        write_candidates(etype_candidates, OUTPUT_DIR)

    print(f"\n完成。")


if __name__ == "__main__":
    main()
