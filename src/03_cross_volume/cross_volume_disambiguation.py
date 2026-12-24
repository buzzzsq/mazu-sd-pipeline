#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cross-Volume Entity Disambiguation Pipeline (Phase 1-6) for DA/DL/BE.

Input:  cross_volume_groups_initial.jsonl (Phase 0 output)
Output: cross_volume_groups_final.jsonl (equivalence classes)

Usage:
  python cross_volume_disambiguation.py [--dry-run] [--phase 1|2|3|4]
"""

import json, os, re, socket, sys, time, unicodedata, urllib.request, urllib.error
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

_bootstrap("Resolve entities across volumes")
ROOT = p('cross_volume')
DEFAULT_LLM_MODEL = "deepseek-v4-pro"
# 配置内的相对路径一律相对本阶段目录解析
CONFIG_PATH = ROOT / "config" / "cross_volume_config.json"
RULES_PATH = ROOT / "config" / "cross_volume_disambiguation_rules.json"
LLM_CONFIG_PATH = ROOT / "config" / "llm_review_config.json"
GROUPS_PATH = ROOT / "data" / "aligned" / "global" / "cross_volume_groups_initial.jsonl"
OUTPUT_GROUPS = ROOT / "data" / "aligned" / "global" / "cross_volume_groups_final.jsonl"
OUTPUT_LINKS = ROOT / "data" / "aligned" / "global" / "cross_volume_links.jsonl"
AUDIT_DIR = ROOT / "reports" / "disambiguation" / "audit"
RELEASE_DIR = ROOT / "reports" / "disambiguation" / "release"
HUMAN_QUEUE = ROOT / "reports" / "disambiguation" / "human_review_queue.csv"
SUMMARY_PATH = ROOT / "reports" / "disambiguation" / "cross_volume_summary.json"

CONFIG = {}
RULES = {}

# ═══════════════════════════════════════════════════════════════════════════════
#  Utilities
# ═══════════════════════════════════════════════════════════════════════════════

def read_jsonl(path: Path):
    if not path.exists(): return []
    r = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line: r.append(json.loads(line))
    return r

def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def write_jsonl(path: Path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

def nfkc(s):
    return unicodedata.normalize("NFKC", s.strip())

def normalize_name(s):
    s = nfkc(s)
    return s.replace("\n","").replace("\r","").replace(" ","").replace("　","")

def parse_json_response(text):
    text = text.strip()
    # Try direct JSON
    try: return json.loads(text)
    except: pass
    # Try to extract JSON array/object
    for pat in [r'\[.*\]', r'\{.*\}']:
        m = re.search(pat, text, re.DOTALL)
        if m:
            try: return json.loads(m.group(0))
            except: pass
    return None

# ═══════════════════════════════════════════════════════════════════════════════
#  Audit Trail
# ═══════════════════════════════════════════════════════════════════════════════

class AuditTrail:
    def __init__(self):
        self.records: list = []
        self.merge_map: dict = {}
        self._next_id = 1

    def record(self, action_type, entity_ids, entity_type, phase, method,
               confidence=1.0, reasoning="", evidence=None, reviewer="rule_engine",
               status="executed"):
        aid = f"XVA_{self._next_id:06d}"
        self._next_id += 1
        rec = {
            "audit_id": aid, "action_type": action_type,
            "entity_ids": entity_ids, "entity_type": entity_type,
            "phase": phase, "method": method, "confidence": confidence,
            "reasoning": reasoning, "evidence": evidence,
            "reviewer": reviewer, "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
        self.records.append(rec)
        return aid

    def record_merge_map(self, src_id, tgt_id, audit_id):
        self.merge_map[src_id] = {"target": tgt_id, "audit_id": audit_id}

    def get_processed_ids(self, phase=None):
        ids = set()
        for r in self.records:
            if phase and r["phase"] != phase: continue
            for eid in r.get("entity_ids", []):
                ids.add(eid)
        return ids

    def save(self):
        AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        write_jsonl(AUDIT_DIR / "cross_volume_audit.jsonl", self.records)
        merge_path = AUDIT_DIR / "cross_volume_merge_map.json"
        with open(merge_path, "w", encoding="utf-8") as f:
            json.dump(self.merge_map, f, ensure_ascii=False, indent=2)


# ═══════════════════════════════════════════════════════════════════════════════
#  ContextBuilder (cross-volume: loads from DA+DL+BE per-source JSONs)
# ═══════════════════════════════════════════════════════════════════════════════

class CrossVolumeContextBuilder:
    def __init__(self):
        self.mention_index: dict = defaultdict(list)
        self.source_meta: dict = {}
        self.entity_meta: dict = {}

    def build(self, config):
        entities_by_id = {}
        # Load all canonical entities to build entity_meta
        for vol_key in ["DA", "DL", "BE"]:
            vol_cfg = config["volumes"][vol_key]
            path = ROOT / vol_cfg["canonical_entities"]
            for e in read_jsonl(path):
                entities_by_id[e["canonical_id"]] = e

        # Load per-source JSONs from each volume
        for vol_key in ["DA", "DL", "BE"]:
            vol_cfg = config["volumes"][vol_key]
            aligned_dir = ROOT / vol_cfg["aligned_dir"]
            if not aligned_dir.exists():
                print(f"  [WARN] aligned_dir not found: {aligned_dir}")
                continue
            pattern = f"MAZU_{vol_key}_*.json"
            files = sorted(aligned_dir.glob(pattern))
            print(f"  {vol_key}: loading {len(files)} per-source files...")
            for sf in files:
                try: data = read_json(sf)
                except Exception: continue
                sr = data.get("source_record", {})
                sid = sr.get("source_id", "")
                if sid and sid not in self.source_meta:
                    self.source_meta[sid] = {
                        "source_id": sid,
                        "title": sr.get("title", ""),
                        "entry_no": str(sr.get("entry_no", "")),
                        "volume": vol_key,
                    }
                mention_by_id = {em.get("mention_id",""): em for em in data.get("entity_mentions", [])}
                for cl in data.get("canonical_links", []):
                    cid = cl.get("canonical_id"); mid = cl.get("mention_id")
                    if not cid or not mid: continue
                    ment = mention_by_id.get(mid)
                    if not ment: continue
                    self.mention_index[cid].append({
                        "source_id": sid,
                        "mention_text": ment.get("mention_text", ""),
                        "evidence_text": ment.get("evidence_text") or ment.get("mention_text", ""),
                        "volume": vol_key,
                    })
                    if cid not in self.entity_meta and cid in entities_by_id:
                        self.entity_meta[cid] = entities_by_id[cid]

    def get_contexts(self, canonical_id, max_n=3, char_limit=400):
        mentions = self.mention_index.get(canonical_id, [])
        lines = []; seen = set()
        by_source = defaultdict(list)
        for m in mentions:
            by_source[m["source_id"]].append(m)
        for sid, ms in by_source.items():
            if len(lines) >= max_n: break
            ev = ms[0]["evidence_text"].strip()
            if not ev or ev in seen: continue
            seen.add(ev)
            if len(ev) > char_limit: ev = ev[:char_limit] + "..."
            meta = self.source_meta.get(sid, {})
            title = meta.get("title", "")
            vol = meta.get("volume", "")
            prefix = f"[{vol}:{sid} 《{title}》] " if title else f"[{vol}:{sid}] "
            lines.append(prefix + ev)
        return lines


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 1 — Rule Engine
# ═══════════════════════════════════════════════════════════════════════════════

class CrossVolumeRuleEngine:
    SIMP2TRAD = {
        "庙":"廟","宫":"宮","后":"後","妈":"媽","爷":"爺","将":"將","军":"軍",
        "龙":"龍","风":"風","灵":"靈","济":"濟","护":"護","国":"國","广":"廣",
        "应":"應","圣":"聖","纯":"純","顺":"順","尔":"爾","铁":"鐵","丝":"絲",
        "头":"頭","关":"關","台":"臺","湾":"灣","厦":"廈","苏":"蘇","宁":"寧",
        "县":"縣","浙":"浙","汇":"匯","处":"處","庄":"莊","阳":"陽","阴":"陰",
        "卫":"衛","丽":"麗","盐":"鹽","沟":"溝","坝":"壩","桥":"橋","门":"門",
        "宝":"寶","冈":"岡","滨":"濱",
    }
    SKIP_AUTO_MERGE = {"Temple", "Person"}

    def __init__(self, audit: AuditTrail):
        self.audit = audit
        self.rules = RULES

    def run(self, groups):
        print(f"\n{'='*60}\n  Phase 1: Rule Engine (Cross-Volume)\n{'='*60}")
        merge_map = {}
        groups_by_id = {g["group_id"]: g for g in groups}

        # 1. Normalized name equivalence (within same entity_type)
        lb_count = 0
        type_name_groups = defaultdict(list)
        for g in groups:
            etype = g["entity_type"]
            if etype in self.SKIP_AUTO_MERGE: continue
            pname_norm = normalize_name(g["primary_name"])
            type_name_groups[(etype, pname_norm)].append(g)

        for (etype, _), grp_list in type_name_groups.items():
            if len(grp_list) < 2: continue
            primary = max(grp_list, key=lambda g: g["total_mentions"])
            for g in grp_list:
                if g["group_id"] == primary["group_id"]: continue
                aid = self.audit.record(
                    "auto_merge", [g["group_id"], primary["group_id"]],
                    etype, "rule_engine", "normalized_name_match",
                    confidence=0.95,
                    reasoning=f"归一化名称相同: '{g['primary_name']}' = '{primary['primary_name']}'",
                    status="executed")
                self.audit.record_merge_map(g["group_id"], primary["group_id"], aid)
                merge_map[g["group_id"]] = primary["group_id"]
                lb_count += 1

        # 2. Known aliases from rules
        alias_count = 0
        alias_map = {}
        for etype_key in ["deity", "temple", "location"]:
            for entry in self.rules.get(etype_key, {}).get("known_aliases", []):
                canon = normalize_name(entry["canonical_name"])
                for alias in entry.get("aliases", []):
                    alias_map[(etype_key, normalize_name(alias))] = (canon, entry.get("note", ""))

        for g in groups:
            if g["group_id"] in merge_map: continue
            etype = g["entity_type"]
            etype_key = etype.lower()
            if etype_key not in ["deity", "temple", "location"]: continue
            nname = normalize_name(g["primary_name"])
            key = (etype_key, nname)
            if key in alias_map:
                canon_name, note = alias_map[key]
                # Find the canonical group
                canon_groups = [og for og in groups
                                if og["entity_type"] == etype
                                and normalize_name(og["primary_name"]) == canon_name
                                and og["group_id"] != g["group_id"]]
                if canon_groups:
                    primary = canon_groups[0]
                    aid = self.audit.record(
                        "auto_merge", [g["group_id"], primary["group_id"]],
                        etype, "rule_engine", "known_alias",
                        confidence=0.90,
                        reasoning=f"已知别名: '{g['primary_name']}' → '{primary['primary_name']}' ({note})",
                        status="executed")
                    self.audit.record_merge_map(g["group_id"], primary["group_id"], aid)
                    merge_map[g["group_id"]] = primary["group_id"]
                    alias_count += 1

        print(f"  Auto-merge (normalized name): {lb_count}")
        print(f"  Auto-merge (known aliases):   {alias_count}")
        print(f"  Total auto-merge:              {lb_count + alias_count}")
        return merge_map


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 2 — Same-Name Cross-Volume Verification
# ═══════════════════════════════════════════════════════════════════════════════

class CrossVolumePairwiseDisambiguator:
    """LLM pairwise disambiguation for same-name cross-volume entity groups."""

    def __init__(self, ctx: CrossVolumeContextBuilder, audit: AuditTrail, api_key: str):
        self.ctx = ctx; self.audit = audit; self.api_key = api_key

    def _load_llm_config(self):
        cfg = read_json(LLM_CONFIG_PATH) if LLM_CONFIG_PATH.exists() else {}
        self.model = cfg.get("model", DEFAULT_LLM_MODEL)
        self.base_url = cfg.get("base_url", "https://api.deepseek.com").rstrip("/")
        self.max_tokens = cfg.get("max_output_tokens", 4096)
        self.timeout = cfg.get("timeout", 120)
        self.max_retries = cfg.get("max_retries", 3)
        self.retry_sleep = cfg.get("retry_sleep", 10)
        self.delay_between = cfg.get("delay_between_batches", 1.0)

    def _call_llm(self, messages):
        url = self.base_url + "/v1/chat/completions"
        body = {"model": self.model, "messages": messages, "temperature": 0,
                "top_p": 1, "max_tokens": self.max_tokens, "stream": False}
        body["thinking"] = {"type": "disabled"}
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(self.max_retries + 1):
            try:
                req = urllib.request.Request(url, data=payload,
                    headers={"Content-Type": "application/json",
                             "Authorization": f"Bearer {self.api_key}"}, method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < self.max_retries:
                    time.sleep(self.retry_sleep * (2 ** attempt)); continue
                if e.code >= 500 and attempt < self.max_retries:
                    time.sleep(self.retry_sleep * (2 ** attempt)); continue
                raise RuntimeError(f"HTTP {e.code}")
            except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError):
                if attempt < self.max_retries:
                    time.sleep(self.retry_sleep * (2 ** attempt)); continue
                raise

    def _build_entity_info(self, canonical_id, vol_entity):
        """Build structured info for one entity in the group."""
        contexts = self.ctx.get_contexts(canonical_id, max_n=3, char_limit=400)
        entity_meta = self.ctx.entity_meta.get(canonical_id, {})
        props = entity_meta.get("canonical_properties", {}) or {}
        return {
            "canonical_id": canonical_id,
            "volume": vol_entity["volume"],
            "primary_name": vol_entity["primary_name"],
            "source_count": vol_entity.get("source_count", 0),
            "mention_count": vol_entity.get("source_evidence_count", 0),
            "contexts": contexts,
            "properties": props,
        }

    def run(self, groups, merge_map):
        self._load_llm_config()
        target_types = CONFIG.get("same_name_types", ["Temple", "Person"])
        candidates = [g for g in groups
                      if g["entity_type"] in target_types
                      and g["total_entities"] >= 2
                      and g["group_id"] not in merge_map]

        print(f"\n{'='*60}\n  Phase 2: Same-Name Cross-Volume Verification\n{'='*60}")
        print(f"  Candidate groups: {len(candidates)}")

        for etype in target_types:
            etype_groups = [g for g in candidates if g["entity_type"] == etype]
            if not etype_groups:
                print(f"\n  [{etype}] No candidates")
                continue

            print(f"\n  [{etype}] {len(etype_groups)} groups to verify")
            for gi, group in enumerate(etype_groups):
                entities = group["volume_entities"]
                if len(entities) < 2: continue

                # Pairwise comparison across volumes
                pairs = []
                for i in range(len(entities)):
                    for j in range(i+1, len(entities)):
                        ea, eb = entities[i], entities[j]
                        if ea["volume"] != eb["volume"]:  # only cross-volume
                            pairs.append((ea, eb))

                if not pairs:
                    self.audit.record(
                        "consistent", [group["group_id"]], etype,
                        "same_name_verify", "single_volume",
                        confidence=0.8, reasoning="Same-volume entities, skip",
                        status="executed")
                    continue

                print(f"    [{gi+1}/{len(etype_groups)}] {group['primary_name']} "
                      f"({len(entities)} entities, {len(pairs)} cross-volume pairs)")

                all_consistent = True
                for ea, eb in pairs:
                    info_a = self._build_entity_info(ea["canonical_id"], ea)
                    info_b = self._build_entity_info(eb["canonical_id"], eb)

                    prompt = self._build_pair_prompt(group["primary_name"], info_a, info_b)
                    messages = [
                        {"role": "system", "content": self._get_system_prompt(etype)},
                        {"role": "user", "content": prompt}
                    ]

                    try:
                        raw = self._call_llm(messages)
                        result = parse_json_response(raw)
                        are_same = result.get("are_same", False) if result else False
                        confidence = result.get("confidence", 0.5) if result else 0.5
                        reasoning = result.get("reasoning", "") if result else ""

                        if not are_same:
                            all_consistent = False
                            self.audit.record(
                                "separate" if len(entities) <= 2 else "flag_diff",
                                [ea["canonical_id"], eb["canonical_id"]], etype,
                                "same_name_verify", "llm_pairwise",
                                confidence=confidence,
                                reasoning=f"LLM判定为异实体: {reasoning[:200]}",
                                reviewer="llm_deepseek_v4", status="executed")
                            print(f"      DIFF: {ea['canonical_id'][:20]} <-> "
                                  f"{eb['canonical_id'][:20]} conf={confidence:.1f}")
                        else:
                            self.audit.record(
                                "consistent",
                                [ea["canonical_id"], eb["canonical_id"]], etype,
                                "same_name_verify", "llm_pairwise",
                                confidence=confidence,
                                reasoning=reasoning[:200],
                                reviewer="llm_deepseek_v4", status="executed")

                    except Exception as e:
                        print(f"      LLM error: {e}")
                        all_consistent = False

                if all_consistent and len(entities) >= 2:
                    self.audit.record(
                        "consistent_group", [group["group_id"]], etype,
                        "same_name_verify", "all_pairs_consistent",
                        confidence=0.85,
                        reasoning=f"所有跨卷pairwise均判定为同一实体",
                        status="executed")

                time.sleep(self.delay_between)

        # Stats
        actions = [r for r in self.audit.records if r["phase"] == "same_name_verify"]
        print(f"\n  Phase 2 done: {len(actions)} audit records")

    def _get_system_prompt(self, etype):
        if etype == "Temple":
            return ("你是妈祖文化与历史地理研究专家。判断不同文献卷（档案/对联/匾额）中提到的同名宫庙是否指向同一座实体建筑。\n\n"
                    "判断维度：\n1. 地理位置是否一致（考虑地名简称/别称/历史沿革）\n2. 祭祀主神是否相同\n"
                    "3. 是否在同一工程/修建/赐匾/祭祀事件中被提及\n4. 时代是否相容\n\n"
                    "注意：同名宫庙遍布各地，名称相同不代表同一实体。上下文不足时倾向保守（判定为不同实体）。\n\n"
                    "严格按要求的 JSON 格式输出，不要添加额外说明。")
        elif etype == "Person":
            return ("你是历史文献研究专家。判断不同文献卷（档案/对联/匾额）中提到的同名人物是否为同一历史人物。\n\n"
                    "判断维度：\n1. 朝代/年代是否一致\n2. 官职/身份/事迹是否匹配\n3. 籍贯/活动地域是否一致\n\n"
                    "同名人物在不同时代/不同身份的情况下应判定为不同实体。\n\n"
                    "严格按要求的 JSON 格式输出，不要添加额外说明。")
        return "你是实体消歧专家。判断不同文献卷中提到的同名实体是否为同一真实世界对象。"

    def _build_pair_prompt(self, name, info_a, info_b):
        parts = [
            f"两处文献卷中均提到「{name}」，判断是否指向同一真实世界实体。", "",
            "═══════════════════════════════════════",
            f"【{info_a['volume']}卷】{info_a['canonical_id']}",
            f"提及次数: {info_a['mention_count']} (跨 {info_a['source_count']} 篇文献)",
        ]
        for j, ctx in enumerate(info_a["contexts"][:3], 1):
            parts.append(f"  上下文{j}: {ctx}")
        parts.extend(["",
            "═══════════════════════════════════════",
            f"【{info_b['volume']}卷】{info_b['canonical_id']}",
            f"提及次数: {info_b['mention_count']} (跨 {info_b['source_count']} 篇文献)",
        ])
        for j, ctx in enumerate(info_b["contexts"][:3], 1):
            parts.append(f"  上下文{j}: {ctx}")
        parts.extend(["",
            "═══════════════════════════════════════",
            "请综合文献上下文进行判断。不同卷（档案/对联/匾额）来源不同，",
            "但提及的可能为同一实体。",
            '输出 JSON：{"are_same": true/false, "confidence": 0.0~1.0, "reasoning": "..."}'
        ])
        return "\n".join(parts)


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 3 — Diff-Name Cross-Volume Matching
# ═══════════════════════════════════════════════════════════════════════════════

def run_phase3_diff_name(ctx: CrossVolumeContextBuilder, audit: AuditTrail,
                         api_key: str, groups, merge_map):
    """Phase 3: Generate and review cross-volume diff-name candidate pairs."""
    print(f"\n{'='*60}\n  Phase 3: Diff-Name Cross-Volume Matching\n{'='*60}")

    target_types = CONFIG.get("diff_name_types", ["Deity", "Temple", "Location", "HonorificTitle"])
    auto_thresh = CONFIG.get("auto_confidence", 0.85)
    llm_min = CONFIG.get("llm_confidence_min", 0.45)

    # Build index: entity_type -> list of (group_id, primary_name, volume_entities)
    type_index = defaultdict(list)
    for g in groups:
        if g["entity_type"] not in target_types: continue
        if g["group_id"] in merge_map: continue  # already merged
        type_index[g["entity_type"]].append(g)

    # Generate candidate pairs using containment + alias matching + similarity
    candidates = _generate_cross_volume_candidates(type_index, merge_map)
    print(f"  Candidate pairs generated: {len(candidates)}")

    # Split by confidence
    auto_pairs = [p for p in candidates if p["confidence"] >= auto_thresh]
    llm_pairs = [p for p in candidates if llm_min <= p["confidence"] < auto_thresh]
    human_pairs = [p for p in candidates if p["confidence"] < llm_min]

    print(f"  Auto-execute (>= {auto_thresh}): {len(auto_pairs)}")
    print(f"  LLM review ({llm_min}-{auto_thresh}): {len(llm_pairs)}")
    print(f"  Human review (< {llm_min}): {len(human_pairs)}")

    # Phase 3a: Auto-execute
    for p in auto_pairs:
        audit.record("auto_merge", [p["group_b_id"], p["group_a_id"]],
                     p["entity_type"], "diff_name_match",
                     f"rule_{p['method']}", confidence=p["confidence"],
                     reasoning=p["reasoning"], status="executed")
        audit.record_merge_map(p["group_b_id"], p["group_a_id"], "auto")
        merge_map[p["group_b_id"]] = p["group_a_id"]
    print(f"  Auto-merged: {len(auto_pairs)}")

    # Phase 3b: LLM Review
    llm_pending = []
    if llm_pairs:
        print(f"\n  --- Phase 3b: LLM Review ({len(llm_pairs)} pairs) ---")
        groups_by_id = {g["group_id"]: g for g in groups}
        llm_pending = _llm_batch_review(llm_pairs, ctx, audit, api_key,
                                        merge_map, groups_by_id) or []

    # Phase 3c: Human queue（低置信候选对 + LLM 判同但置信度不足自动线的对）
    if human_pairs or llm_pending:
        print(f"\n  --- Phase 3c: Human Review Queue "
              f"({len(human_pairs)} 低置信候选 + {len(llm_pending)} 低置信判同) ---")
        _write_human_queue(human_pairs, llm_pending)
        for p in human_pairs:
            audit.record("pending", [p["group_b_id"], p["group_a_id"]],
                         p["entity_type"], "diff_name_match", p["method"],
                         confidence=p["confidence"], reasoning=p["reasoning"],
                         status="pending")

    phase3_actions = [r for r in audit.records if r["phase"] == "diff_name_match"]
    print(f"\n  Phase 3 done: {len(phase3_actions)} audit records")


def _generate_cross_volume_candidates(type_index, merge_map):
    """Generate candidate pairs across cross-volume groups (optimized)."""
    import sys
    candidates = []
    seen = set()

    for etype, etype_groups in type_index.items():
        etype_key = etype.lower()
        n = len(etype_groups)
        print(f"  {etype}: {n} groups, generating candidates...", flush=True)

        # Pre-compute normalized names
        groups_norm = []
        for g in etype_groups:
            if g["group_id"] in merge_map: continue
            nname = normalize_name(g["primary_name"])
            groups_norm.append((g, nname))

        # Bucket by first character for candidate reduction
        buckets = defaultdict(list)
        for g, nname in groups_norm:
            if len(nname) >= 2:
                buckets[nname[0]].append((g, nname))
            else:
                buckets["__SHORT__"].append((g, nname))

        local_count = 0
        # Process within each bucket (only compare same first-char)
        for first_char, bucket in sorted(buckets.items()):
            bn = len(bucket)
            if bn < 2: continue
            for i in range(bn):
                ga, na = bucket[i]
                if len(na) < 2: continue
                vol_a = set(e["volume"] for e in ga["volume_entities"])
                for j in range(i + 1, bn):
                    gb, nb = bucket[j]
                    if len(nb) < 2: continue

                    key = (ga["group_id"], gb["group_id"])
                    if key in seen: continue
                    seen.add(key)

                    # Fast length-ratio filter: skip if one is 5x+ longer
                    len_ratio = min(len(na), len(nb)) / max(len(na), len(nb))
                    if len_ratio < 0.2: continue

                    vol_b = set(e["volume"] for e in gb["volume_entities"])

                    # Strategy 1: Containment (only meaningful if length differs)
                    if len(na) != len(nb):
                        if na in nb or nb in na:
                            candidates.append({
                                "entity_type": etype,
                                "group_a_id": ga["group_id"], "group_b_id": gb["group_id"],
                                "name_a": ga["primary_name"], "name_b": gb["primary_name"],
                                "method": "containment", "confidence": 0.60,
                                "reasoning": f"名称包含: '{ga['primary_name']}' ↔ '{gb['primary_name']}'",
                                "volumes_a": sorted(vol_a), "volumes_b": sorted(vol_b),
                            })
                            local_count += 1
                            continue

                    # Strategy 2: Linebreak normalization
                    na_clean = na.replace("\n","").replace(" ","")
                    nb_clean = nb.replace("\n","").replace(" ","")
                    if na != nb and na_clean == nb_clean:
                        candidates.append({
                            "entity_type": etype,
                            "group_a_id": ga["group_id"], "group_b_id": gb["group_id"],
                            "name_a": ga["primary_name"], "name_b": gb["primary_name"],
                            "method": "linebreak_normalized", "confidence": 0.90,
                            "reasoning": f"去换行/空格后相同: '{ga['primary_name']}' = '{gb['primary_name']}'",
                            "volumes_a": sorted(vol_a), "volumes_b": sorted(vol_b),
                        })
                        local_count += 1
                        continue

                    # Strategy 3: Alias matching using rules (check only short names)
                    if len(na) <= 6 or len(nb) <= 6:
                        matched_alias = False
                        for entry in RULES.get(etype_key, {}).get("known_aliases", []):
                            canon = normalize_name(entry["canonical_name"])
                            aliases = [normalize_name(a) for a in entry.get("aliases", [])]
                            if (na == canon and nb in aliases) or (nb == canon and na in aliases):
                                candidates.append({
                                    "entity_type": etype,
                                    "group_a_id": ga["group_id"], "group_b_id": gb["group_id"],
                                    "name_a": ga["primary_name"], "name_b": gb["primary_name"],
                                    "method": "alias_dict", "confidence": 0.90,
                                    "reasoning": f"别名规则: {entry.get('note','')}",
                                    "volumes_a": sorted(vol_a), "volumes_b": sorted(vol_b),
                                })
                                matched_alias = True; local_count += 1
                                break
                        if matched_alias: continue

                    # Strategy 4: String similarity (only for names of similar length)
                    if 0.5 <= len_ratio <= 2.0 and len(na) >= 3 and len(nb) >= 3:
                        from difflib import SequenceMatcher
                        sim = SequenceMatcher(None, na, nb).ratio()
                        if sim >= 0.80:
                            candidates.append({
                                "entity_type": etype,
                                "group_a_id": ga["group_id"], "group_b_id": gb["group_id"],
                                "name_a": ga["primary_name"], "name_b": gb["primary_name"],
                                "method": "similarity", "confidence": round(sim * 0.6, 2),
                                "reasoning": f"字符串相似度 {sim:.0%}: '{ga['primary_name']}' ↔ '{gb['primary_name']}'",
                                "volumes_a": sorted(vol_a), "volumes_b": sorted(vol_b),
                            })
                            local_count += 1

            if local_count > 0:
                print(f"    bucket '{first_char}' ({bn} groups): {local_count} candidates so far", flush=True)

        print(f"  {etype}: {len(candidates)} total candidates", flush=True)

    return candidates


def _llm_batch_review(pairs, ctx, audit, api_key, merge_map, groups_by_id):
    """LLM batch review of diff-name candidate pairs."""
    cfg = read_json(LLM_CONFIG_PATH) if LLM_CONFIG_PATH.exists() else {}
    model = cfg.get("model", DEFAULT_LLM_MODEL)
    base_url = cfg.get("base_url", "https://api.deepseek.com").rstrip("/")
    max_tokens = cfg.get("max_output_tokens", 4096)
    timeout = cfg.get("timeout", 120)
    max_retries = cfg.get("max_retries", 3)
    retry_sleep = cfg.get("retry_sleep", 10)
    batch_size = cfg.get("batch_size", 5)
    delay = cfg.get("delay_between_batches", 1.0)
    ctx_max = cfg.get("max_context_per_entity", 3)
    ctx_limit = cfg.get("context_char_limit", 400)

    def call_llm(messages):
        url = base_url + "/v1/chat/completions"
        body = {"model": model, "messages": messages, "temperature": 0,
                "top_p": 1, "max_tokens": max_tokens, "stream": False}
        body["thinking"] = {"type": "disabled"}
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(max_retries + 1):
            try:
                req = urllib.request.Request(url, data=payload,
                    headers={"Content-Type": "application/json",
                             "Authorization": f"Bearer {api_key}"}, method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < max_retries:
                    time.sleep(retry_sleep * (2 ** attempt)); continue
                if e.code >= 500 and attempt < max_retries:
                    time.sleep(retry_sleep * (2 ** attempt)); continue
                raise RuntimeError(f"HTTP {e.code}")
            except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError):
                if attempt < max_retries:
                    time.sleep(retry_sleep * (2 ** attempt)); continue
                raise

    system = ("你是妈祖文献史料实体消歧专家。判断不同文献卷（档案DA/对联DL/匾额BE）中不同名称的实体是否指向同一真实世界对象。\n\n"
              "注意：\n- 不同卷可能从不同角度描述同一实体（如 DA 记为天后宫，DL 题联记为妈祖庙）\n"
              "- 别名、简称、雅称很常见\n- 地名简称/历史沿革需要考虑\n- 上下文不足时倾向保守\n\n"
              "严格按要求的 JSON 数组格式输出，不要添加额外说明。")

    auto_thresh = CONFIG.get("auto_confidence", 0.85)
    total = len(pairs)
    num_batches = (total + batch_size - 1) // batch_size
    merge_count = 0; reject_count = 0; pending_count = 0
    pending_items = []

    for bi in range(0, total, batch_size):
        batch = pairs[bi:bi+batch_size]
        batch_num = bi // batch_size + 1

        # Build prompt
        lines = [f"判断以下 {len(batch)} 对跨卷实体是否指向同一真实世界实体：\n"]
        for pi, p in enumerate(batch, 1):
            # Get contexts for each group's entities
            ga = groups_by_id.get(p["group_a_id"], {})
            gb = groups_by_id.get(p["group_b_id"], {})

            ctx_a = []
            for ve in ga.get("volume_entities", [])[:2]:
                ctx_a.extend(ctx.get_contexts(ve["canonical_id"], max_n=2, char_limit=ctx_limit))

            ctx_b = []
            for ve in gb.get("volume_entities", [])[:2]:
                ctx_b.extend(ctx.get_contexts(ve["canonical_id"], max_n=2, char_limit=ctx_limit))

            lines.append(f"--- pair {pi} ---")
            lines.append(f"type: {p['entity_type']}")
            lines.append(f"Entity A: {p['name_a']} ({p['group_a_id']}) [{', '.join(p.get('volumes_a',[]))}]")
            for j, c in enumerate(ctx_a[:3], 1):
                lines.append(f"  [{j}] {c}")
            lines.append(f"Entity B: {p['name_b']} ({p['group_b_id']}) [{', '.join(p.get('volumes_b',[]))}]")
            for j, c in enumerate(ctx_b[:3], 1):
                lines.append(f"  [{j}] {c}")
            lines.append("")

        lines.append('输出 JSON 数组: [{"pair_index":1,"are_same":true,"confidence":0.92,"reasoning":"..."},...]')
        prompt = "\n".join(lines)

        try:
            raw = call_llm([{"role": "system", "content": system}, {"role": "user", "content": prompt}])
            results = parse_json_response(raw)
            if not isinstance(results, list):
                print(f"  [batch {batch_num}/{num_batches}] LLM returned non-list, skipping")
                continue

            for ri, result in enumerate(results):
                if ri >= len(batch): break
                p = batch[ri]
                are_same = result.get("are_same", False)
                conf = result.get("confidence", 0.5)
                reasoning = result.get("reasoning", "")

                if are_same and conf >= auto_thresh:
                    audit.record("merge", [p["group_b_id"], p["group_a_id"]],
                                 p["entity_type"], "diff_name_match", "llm_cross_volume",
                                 confidence=conf, reasoning=reasoning[:300],
                                 reviewer="llm_deepseek_v4", status="executed")
                    audit.record_merge_map(p["group_b_id"], p["group_a_id"], f"llm_{bi+ri}")
                    merge_map[p["group_b_id"]] = p["group_a_id"]
                    merge_count += 1
                elif are_same is False and conf >= auto_thresh:
                    audit.record("reject", [p["group_b_id"], p["group_a_id"]],
                                 p["entity_type"], "diff_name_match", "llm_cross_volume",
                                 confidence=conf, reasoning=reasoning[:300],
                                 reviewer="llm_deepseek_v4", status="executed")
                    reject_count += 1
                else:
                    # 判同但置信度不足（或判异但置信度不足）：一律不合并，留待人工复核
                    audit.record("merge" if are_same else "reject",
                                 [p["group_b_id"], p["group_a_id"]],
                                 p["entity_type"], "diff_name_match", "llm_cross_volume",
                                 confidence=conf, reasoning=reasoning[:300],
                                 reviewer="llm_deepseek_v4", status="pending")
                    pending_items.append((p, conf, reasoning[:300]))
                    pending_count += 1

            print(f"  [batch {batch_num}/{num_batches}] {len(batch)} pairs, "
                  f"merges={merge_count} rejects={reject_count} pending={pending_count}")

        except Exception as e:
            print(f"  [batch {batch_num}/{num_batches}] LLM error: {e}")
            for p in batch:
                audit.record("pending", [p["group_b_id"], p["group_a_id"]],
                             p["entity_type"], "diff_name_match", "llm_cross_volume",
                             confidence=0.5, reasoning=f"LLM调用失败: {e}",
                             status="pending")

        time.sleep(delay)

    print(f"  LLM merges: {merge_count}, LLM rejects: {reject_count}, pending: {pending_count}")
    return pending_items


def _write_human_queue(pairs, llm_pending=()):
    """写人工审核队列：低置信候选对 + LLM 判为同一实体但置信度不足自动线的对。"""
    HUMAN_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    with open(HUMAN_QUEUE, "w", encoding="utf-8-sig") as f:
        f.write("pair_index,entity_type,name_a,group_a_id,name_b,group_b_id,method,confidence,reasoning\n")
        i = 0
        for p in pairs:
            i += 1
            f.write(f"{i},{p['entity_type']},{p['name_a']},{p['group_a_id']},"
                    f"{p['name_b']},{p['group_b_id']},{p['method']},{p['confidence']},"
                    f"\"{p['reasoning']}\"\n")
        for p, conf, reasoning in llm_pending:
            i += 1
            f.write(f"{i},{p['entity_type']},{p['name_a']},{p['group_a_id']},"
                    f"{p['name_b']},{p['group_b_id']},llm_cross_volume_pending,{conf},"
                    f"\"{reasoning}\"\n")
    print(f"  Written to: {HUMAN_QUEUE}")


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 4-6 — Apply + Report
# ═══════════════════════════════════════════════════════════════════════════════

def run_phase456(groups, audit: AuditTrail, merge_map):
    print(f"\n{'='*60}\n  Phase 4-6: Apply + Report\n{'='*60}")

    # Phase 4: Collect pending
    pending = [r for r in audit.records if r["status"] == "pending"]
    print(f"  Phase 4 — Pending records: {len(pending)}")
    if pending:
        print(f"    Queue: {HUMAN_QUEUE}")

    # Phase 5: Apply merges to group list
    # Resolve merge chains: group_id → final group_id
    final_map = {}
    for gid in [g["group_id"] for g in groups]:
        resolved = gid
        visited = set()
        while resolved in merge_map and resolved not in visited:
            visited.add(resolved)
            resolved = merge_map[resolved]
        final_map[gid] = resolved

    # Build final groups
    final_groups = defaultdict(lambda: {
        "group_id": "", "entity_type": "", "representative_name": "",
        "volume_entities": [], "volumes": set(), "total_mentions": 0,
        "source_group_ids": [], "status": "active"
    })

    for g in groups:
        fgid = final_map[g["group_id"]]
        fg = final_groups[fgid]
        if not fg["group_id"]:
            fg["group_id"] = fgid
            fg["entity_type"] = g["entity_type"]
            fg["representative_name"] = g["primary_name"]
        fg["source_group_ids"].append(g["group_id"])
        for ve in g["volume_entities"]:
            fg["volume_entities"].append(ve)
            fg["volumes"].add(ve["volume"])
        fg["total_mentions"] += g.get("total_mentions", 0)

    final_list = []
    for fgid, fg in final_groups.items():
        fg["volumes"] = sorted(fg["volumes"])
        fg["total_entities"] = len(fg["volume_entities"])
        # Deduplicate volume_entities by canonical_id
        seen_cids = set()
        deduped = []
        for ve in fg["volume_entities"]:
            if ve["canonical_id"] not in seen_cids:
                seen_cids.add(ve["canonical_id"])
                deduped.append(ve)
        fg["volume_entities"] = deduped
        fg["total_entities"] = len(deduped)
        final_list.append(fg)

    # Sort: multi-volume first
    final_list.sort(key=lambda g: (-len(g["volumes"]), -g["total_mentions"]))

    # Re-assign group IDs
    for i, fg in enumerate(final_list):
        etype = fg["entity_type"]
        prefix = CONFIG["canonical_prefix_map"].get(etype, "XX")
        fg["group_id"] = f"XV_{prefix}_{i+1:05d}"

    # Write outputs
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    write_jsonl(OUTPUT_GROUPS, final_list)
    print(f"  Final groups: {len(final_list)} → {OUTPUT_GROUPS}")

    # Write cross-volume links (canonical_id → group_id)
    links = []
    for fg in final_list:
        for ve in fg["volume_entities"]:
            links.append({
                "canonical_id": ve["canonical_id"],
                "volume": ve["volume"],
                "cross_volume_group_id": fg["group_id"],
                "entity_type": fg["entity_type"],
                "is_merged": len(fg["source_group_ids"]) > 1,
            })
    write_jsonl(OUTPUT_LINKS, links)
    print(f"  Cross-volume links: {len(links)} → {OUTPUT_LINKS}")

    # Phase 6: Summary
    executed = [r for r in audit.records if r["status"] == "executed"]
    pending_final = [r for r in audit.records if r["status"] == "pending"]

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_actions": len(audit.records),
        "executed": len(executed),
        "pending": len(pending_final),
        "by_action_type": dict(Counter(r["action_type"] for r in executed)),
        "by_phase": dict(Counter(r["phase"] for r in executed)),
        "by_entity_type": dict(Counter(r["entity_type"] for r in audit.records)),
        "input_entities": sum(g["total_entities"] for g in groups),
        "input_groups": len(groups),
        "final_groups": len(final_list),
        "final_links": len(links),
        "multi_volume_groups": sum(1 for fg in final_list if len(fg["volumes"]) >= 2),
        "single_volume_groups": sum(1 for fg in final_list if len(fg["volumes"]) == 1),
    }

    with open(SUMMARY_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"  Summary: {SUMMARY_PATH}")

    # Print summary
    print(f"\n{'='*60}")
    print(f"  CROSS-VOLUME DISAMBIGUATION COMPLETE")
    print(f"{'='*60}")
    print(f"  Input:            {summary['input_groups']} groups ({summary['input_entities']} entities)")
    print(f"  Final groups:     {summary['final_groups']}")
    print(f"  Multi-volume:     {summary['multi_volume_groups']} (cross-volume matches)")
    print(f"  Single-volume:    {summary['single_volume_groups']}")
    print(f"  Total actions:    {summary['total_actions']} ({summary['executed']} executed, {summary['pending']} pending)")
    print(f"  By type:          {summary['by_entity_type']}")

    return final_list, links, summary


# ═══════════════════════════════════════════════════════════════════════════════
#  Main Pipeline
# ═══════════════════════════════════════════════════════════════════════════════

def load_api_key():
    key_path = ROOT / "llm" / "key.txt"
    if key_path.exists():
        text = open(key_path, "r", encoding="utf-8-sig").read().strip()
        lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
        # If multiple lines, prefer the one starting with sk-
        for l in lines:
            if l.startswith("sk-"):
                return l
        # Fallback: return first non-empty line
        if lines:
            return lines[0]
    return os.environ.get("DEEPSEEK_API_KEY", "")


def main():
    global CONFIG, RULES
    import argparse
    parser = argparse.ArgumentParser(description="Cross-Volume Entity Disambiguation (DA/DL/BE)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--phase", type=str, default=None, help="1|2|3|4 (4=apply+report)")
    parser.add_argument("--resume", action="store_true", help="Resume from existing audit")
    args = parser.parse_args()

    CONFIG = read_json(CONFIG_PATH)
    RULES = read_json(RULES_PATH) if RULES_PATH.exists() else {}

    api_key = load_api_key()
    if not api_key and not args.dry_run:
        print("[ERROR] No API key found")
        sys.exit(1)

    # Load initial groups
    print(f"Loading cross-volume groups...")
    groups = read_jsonl(GROUPS_PATH)
    print(f"  Groups loaded: {len(groups)}")

    if args.dry_run:
        multi_vol = [g for g in groups if g["is_multi_volume"]]
        same_name = [g for g in multi_vol if g["entity_type"] in CONFIG.get("same_name_types", [])]
        print(f"\n{'='*60}\n  DRY-RUN: Cross-Volume Disambiguation Summary\n{'='*60}")
        print(f"  Phase 1 (rule engine): estimating auto-merges...")
        print(f"  Phase 2 (same-name):   {len(same_name)} multi-volume groups (Temple/Person)")
        # Estimate Phase 3 candidates
        print(f"  Phase 3 (diff-name):   estimate via generate_candidates")
        return

    # Build cross-volume context
    print(f"\nBuilding cross-volume context...")
    ctx = CrossVolumeContextBuilder()
    ctx.build(CONFIG)
    print(f"  Sources indexed: {len(ctx.source_meta)}")
    print(f"  Mention index entries: {sum(len(v) for v in ctx.mention_index.values())}")

    audit = AuditTrail()
    merge_map = {}

    # Phase 1
    if not args.phase or "1" in args.phase:
        engine = CrossVolumeRuleEngine(audit)
        merge_map = engine.run(groups)

    # Phase 2
    if not args.phase or "2" in args.phase:
        if not args.dry_run:
            disambiguator = CrossVolumePairwiseDisambiguator(ctx, audit, api_key)
            disambiguator.run(groups, merge_map)

    # Phase 3
    if not args.phase or "3" in args.phase:
        # Attach group entity info to pairs for context building
        # First enrich the candidates with group metadata
        groups_by_id = {g["group_id"]: g for g in groups}
        run_phase3_diff_name(ctx, audit, api_key, groups, merge_map)

    # Phase 4-6
    if not args.phase or "4" in args.phase:
        run_phase456(groups, audit, merge_map)

    # Save audit
    audit.save()
    print(f"\nPipeline complete.")


if __name__ == "__main__":
    main()
