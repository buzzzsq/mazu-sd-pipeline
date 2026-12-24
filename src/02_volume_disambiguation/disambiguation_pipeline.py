#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
████ 妈祖文献实体消歧管线 ████

六阶段可追溯消歧流程，从 canonical entities 到最终知识图谱实体层。

Phase 0 — Alignment:    NFKC 精确匹配 → canonical entities (align_entities.py)
Phase 1 — Rule Engine:  异体字/繁简/换行/已知别名 → auto-merge + audit
Phase 2 — Same-name:    LLM source-level pairwise + Union-Find 聚类（Temple/Person）
Phase 3 — Diff-name:    LLM 批处理异名候选对匹配
Phase 4 — Human Review: 低置信/冲突 → 人工审核队列 CSV
Phase 5 — Apply:        合并/拆分写回 canonical entities + links
Phase 6 — Report:       最终报告与实体库快照

Usage:
  python disambiguation_pipeline.py                     # Phase 1-6 全流程
  python disambiguation_pipeline.py --phase 1           # 仅规则引擎
  python disambiguation_pipeline.py --phase 2           # 仅同名消歧 (Temple+Person)
  python disambiguation_pipeline.py --phase 2 --resume  # 续跑 Phase 2
  python disambiguation_pipeline.py --phase 3           # 仅异名匹配
  python disambiguation_pipeline.py --phase 5           # 仅应用 (Phase 5)
  python disambiguation_pipeline.py --dry-run           # 统计预览
"""

from __future__ import annotations

import argparse, csv, json, os, re, socket, sys, time, traceback, unicodedata
import urllib.error, urllib.request
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# ═══════════════════════════════════════════════════════════════════════════════
#  Paths
# ═══════════════════════════════════════════════════════════════════════════════
# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap

from common.paths import p
_bootstrap("Resolve entities within a volume")
ROOT = p('volume_disambiguation')
ALIGNED_DIR = ROOT / "data" / "aligned_full"
GLOBAL_DIR = ALIGNED_DIR / "global"
CANONICAL_PATH = GLOBAL_DIR / "canonical_entities.jsonl"
CANONICAL_LINKS_PATH = GLOBAL_DIR / "canonical_links.jsonl"
CANDIDATES_PATH = ROOT / "reports" / "disambiguation" / "candidate_pairs.jsonl"
RULES_PATH = ROOT / "config" / "disambiguation_rules.json"
OUTPUT_DIR = ROOT / "reports" / "disambiguation"
AUDIT_DIR = OUTPUT_DIR / "audit"
RELEASE_DIR = OUTPUT_DIR / "release"
KEY_FILE = ROOT / "llm" / "key.txt"
PROJECT_CORE_KEY = ROOT.parent / "00_project_core" / "llm" / "key.txt"

# Effective entity retirement guards: historical records remain unchanged.
from split_parent_guard import (
    UnresolvedSplitReference, effective_candidates, resolve_mention, retired_entities,
    validate_active_export, validate_merge_map,
)
def retirement_index(entities):
    return retired_entities(entities, ROOT / "reports" / "disambiguation") | retired_entities([], OUTPUT_DIR)
def saved_split_parents():
    parents = set()
    for path in (ROOT / "reports" / "disambiguation" / "release" / "split_map.json", OUTPUT_DIR / "release" / "split_map.json"):
        if path.exists(): parents.update(read_json(path))
    return parents

# ID prefix mapping
PREFIX_MAP = {
    "Person": "CP", "Deity": "CD", "Location": "CL", "Event": "CE",
    "Time": "CT", "Artifact": "CA", "Temple": "TM", "HonorificTitle": "CH",
    "Concept": "CC", "Organization": "CO",
}

# ═══════════════════════════════════════════════════════════════════════════════
#  Config
# ═══════════════════════════════════════════════════════════════════════════════
CONFIG: Dict[str, Any] = {
    "model": "deepseek-v4-pro",
    "base_url": "https://api.deepseek.com",
    "temperature": 0, "top_p": 1, "max_output_tokens": 4096,
    "timeout": 120, "max_retries": 3, "retry_sleep": 10,
    "disable_thinking": True, "stream": False,
    "same_name_types": ["Temple", "Person"],
    "diff_name_types": ["Deity", "Temple", "Location", "HonorificTitle"],
    "auto_confidence": 0.85, "llm_confidence_min": 0.45,
    "same_name_sample_size": 6, "same_name_min_docs": 2,
    "diff_name_batch_size": 5, "context_char_limit": 400,
    "context_max_per_entity": 3, "delay_between_batches": 2,
}

SYSTEM_PROMPT = """你是中国历史文献与妈祖文化研究专家。判断古籍实体提及是否指向同一真实世界实体。

每条证据标注为 [文献ID 《标题》] 原文。通过上下文综合判断，尤其注意地理位置、时代、人物关系。

判断原则：
1. 表面差异忽略：换行/空格/繁简/异体字差异 → 同一实体 (>=0.95)
2. 同实异名：同一神祇的不同封号(妈祖=天后=天妃)、地点的古今异名(闽=福建) → 同一实体
3. 宫庙详略：简称全称是否同庙 → 必须上下文确认地点、祭祀对象一致，不能仅凭名称包含判定
4. 同名异实：同名宫庙(都叫天后宫)地点不同 → 不同实体
5. 层级不同：福建省 ≠ 福建泉州府 → 不同实体
6. 上下文优先：明显不同 → 不同实体；不足以判断 → 同一实体但降置信度

严格按要求的 JSON 格式输出，不要添加额外说明。"""


# ═══════════════════════════════════════════════════════════════════════════════
#  Utilities
# ═══════════════════════════════════════════════════════════════════════════════
def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s.strip())

def read_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))

def read_jsonl(p: Path) -> List[Dict]:
    if not p.exists(): return []
    rows = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            if line.strip(): rows.append(json.loads(line))
    return rows

def write_jsonl(p: Path, rows: List[Dict]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")

def write_json(p: Path, d: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def csv_write(rows: List[Dict], path: Path, fields: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows: w.writerow(r)

def load_api_key() -> Optional[str]:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key: return key
    for kf in [KEY_FILE, PROJECT_CORE_KEY]:
        if not kf.exists(): continue
        text = kf.read_text(encoding="utf-8-sig").strip()
        if not text: continue
        if text.startswith("{"):
            for v in json.loads(text).values():
                if v and "sk-" in str(v): return str(v).strip()
        lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
        for l in lines:
            if "=" in l:
                v = l.split("=", 1)[1].strip().strip('"').strip("'")
                if v.startswith("sk-"): return v
        if len(lines) >= 2 and lines[1].startswith("sk-"): return lines[1]
        if lines and lines[0].startswith("sk-"): return lines[0]
    return None

def call_llm(messages: List[Dict], api_key: str) -> str:
    url = CONFIG["base_url"].rstrip("/") + "/v1/chat/completions"
    body = {
        "model": CONFIG["model"], "messages": messages,
        "temperature": CONFIG["temperature"], "top_p": CONFIG["top_p"],
        "max_tokens": CONFIG["max_output_tokens"], "stream": False,
    }
    if CONFIG.get("disable_thinking", True):
        body["thinking"] = {"type": "disabled"}
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    mr, rs = CONFIG["max_retries"], CONFIG["retry_sleep"]
    for attempt in range(mr + 1):
        try:
            req = urllib.request.Request(url, data=payload,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}, method="POST")
            with urllib.request.urlopen(req, timeout=CONFIG["timeout"]) as resp:
                return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < mr: time.sleep(rs * (2 ** attempt)); continue
            if e.code >= 500 and attempt < mr: time.sleep(rs * (2 ** attempt)); continue
            raise RuntimeError(f"HTTP {e.code}")
        except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError) as ex:
            if attempt < mr: time.sleep(rs * (2 ** attempt)); continue
            raise RuntimeError(f"Network: {ex}")

def parse_json_response(text: str) -> Optional[Any]:
    text = text.strip()
    if not text: return None
    try: return json.loads(text)
    except json.JSONDecodeError: pass
    for m in re.finditer(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL):
        try: return json.loads(m.group(1))
        except json.JSONDecodeError: continue
    s = text.find("[") if text.startswith("[") else text.find("{")
    if s == -1: return None
    e = text.rfind("]") if text[s] == "[" else text.rfind("}")
    if e > s:
        try: return json.loads(text[s:e+1])
        except json.JSONDecodeError: pass
    return None

def normalize_name(s: str, simp2trad: Dict[str, str]) -> str:
    """NFKC + strip newlines/spaces + simplified -> traditional."""
    s = nfkc(s)
    s = s.replace("\n", "").replace("\r", "").replace(" ", "").replace("　", "")
    return "".join(simp2trad.get(ch, ch) for ch in s)


# ═══════════════════════════════════════════════════════════════════════════════
#  AuditTrail — 全流程审计日志管理器
# ═══════════════════════════════════════════════════════════════════════════════
class AuditTrail:
    """全流程审计日志管理器。"""

    def __init__(self, output_dir: Path):
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._path = output_dir / "disambiguation_audit.jsonl"
        self._merge_map_path = output_dir / "merge_map.jsonl"
        self._counter = self._load_counter()

    def _load_counter(self) -> int:
        if not self._path.exists(): return 0
        count = 0
        with open(self._path, "r", encoding="utf-8") as f:
            for _ in f: count += 1
        return count

    def record(self, action_type: str, entity_ids: List[str], entity_type: str,
               phase: str, method: str, confidence: Optional[float], reasoning: str,
               evidence: Optional[Dict[str, Any]] = None,
               before_state: Optional[Dict[str, Any]] = None,
               after_state: Optional[Dict[str, Any]] = None,
               reviewer: str = "rule_engine", status: str = "executed") -> str:
        self._counter += 1
        action_id = f"AUD_{self._counter:06d}"
        record = {
            "action_id": action_id, "action_type": action_type,
            "entity_ids": entity_ids, "entity_type": entity_type,
            "phase": phase, "method": method, "confidence": confidence,
            "reasoning": reasoning, "evidence": evidence,
            "before_state": before_state, "after_state": after_state,
            "reviewer": reviewer,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
        }
        with open(self._path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return action_id

    def record_merge_map(self, from_id: str, to_id: str, action_id: str) -> None:
        record = {"from_canonical_id": from_id, "to_canonical_id": to_id,
                  "action_id": action_id, "created_at": datetime.now(timezone.utc).isoformat()}
        with open(self._merge_map_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def record_split_map(self, original_id: str, new_ids: List[str], action_id: str) -> None:
        record = {"original_canonical_id": original_id, "new_canonical_ids": new_ids,
                  "action_id": action_id, "created_at": datetime.now(timezone.utc).isoformat()}
        with open(self._merge_map_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def load_merge_map(self) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        if not self._merge_map_path.exists(): return mapping
        with open(self._merge_map_path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip(): continue
                rec = json.loads(line)
                if rec.get("from_canonical_id"):
                    mapping[rec["from_canonical_id"]] = rec["to_canonical_id"]
        return mapping

    def get_processed_ids(self, phase: Optional[str] = None) -> set:
        ids = set()
        if not self._path.exists(): return ids
        with open(self._path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip(): continue
                rec = json.loads(line)
                if phase and rec.get("phase") != phase: continue
                for eid in rec.get("entity_ids", []):
                    ids.add(eid)
        return ids

    def summary(self) -> Dict[str, Any]:
        if not self._path.exists(): return {"total": 0}
        actions = []
        with open(self._path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip(): actions.append(json.loads(line))
        by_type = Counter(a["action_type"] for a in actions)
        by_phase = Counter(a["phase"] for a in actions)
        by_entity = Counter(a["entity_type"] for a in actions)
        return {
            "total_actions": len(actions),
            "by_action_type": dict(by_type), "by_phase": dict(by_phase),
            "by_entity_type": dict(by_entity),
            "audit_path": str(self._path), "merge_map_path": str(self._merge_map_path),
        }


# ═══════════════════════════════════════════════════════════════════════════════
#  Union-Find
# ═══════════════════════════════════════════════════════════════════════════════
class UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x: int) -> int:
        if self.parent[x] != x:
            self.parent[x] = self.find(self.parent[x])
        return self.parent[x]

    def union(self, x: int, y: int) -> None:
        rx, ry = self.find(x), self.find(y)
        if rx == ry: return
        if self.rank[rx] < self.rank[ry]: self.parent[rx] = ry
        elif self.rank[rx] > self.rank[ry]: self.parent[ry] = rx
        else: self.parent[ry] = rx; self.rank[rx] += 1

    def connected(self, x: int, y: int) -> bool:
        return self.find(x) == self.find(y)

    def components(self) -> List[List[int]]:
        groups: Dict[int, List[int]] = defaultdict(list)
        for i in range(len(self.parent)):
            groups[self.find(i)].append(i)
        return list(groups.values())


# ═══════════════════════════════════════════════════════════════════════════════
#  ContextBuilder
# ═══════════════════════════════════════════════════════════════════════════════
class ContextBuilder:
    """为每个 canonical entity 构建 LLM 可用的丰富上下文。"""

    def __init__(self):
        self.mention_index: Dict[str, List[Dict]] = defaultdict(list)
        self.source_meta: Dict[str, Dict] = {}
        self.entity_meta: Dict[str, Dict] = {}

    def build(self, source_files: List[Path], entities: List[Dict]) -> None:
        entities_by_id = {e["canonical_id"]: e for e in entities}
        for sf in source_files:
            try: data = read_json(sf)
            except Exception: continue
            sr = data.get("source_record", {})
            sid = sr.get("source_id", "")
            if sid and sid not in self.source_meta:
                self.source_meta[sid] = {
                    "source_id": sid, "title": sr.get("title", ""),
                    "entry_no": str(sr.get("entry_no", "")),
                }
            mention_by_id = {em.get("mention_id", ""): em for em in data.get("entity_mentions", [])}
            for cl in data.get("canonical_links", []):
                cid = cl.get("canonical_id"); mid = cl.get("mention_id")
                if not cid or not mid: continue
                ment = mention_by_id.get(mid)
                if not ment: continue
                self.mention_index[cid].append({
                    "source_id": ment.get("source_id", ""),
                    "mention_text": ment.get("mention_text", ""),
                    "evidence_text": ment.get("evidence_text") or ment.get("mention_text") or "",
                })
                if cid not in self.entity_meta and cid in entities_by_id:
                    self.entity_meta[cid] = entities_by_id[cid]

    def get_contexts(self, canonical_id: str, max_n: int = 6, char_limit: int = 400) -> List[str]:
        mentions = self.mention_index.get(canonical_id, [])
        lines: List[str] = []
        seen = set()
        by_source: Dict[str, List[Dict]] = defaultdict(list)
        for m in mentions:
            by_source[m["source_id"]].append(m)
        for sid, ms in by_source.items():
            if len(lines) >= max_n: break
            m = ms[0]; ev = m["evidence_text"].strip()
            if not ev or ev in seen: continue
            seen.add(ev)
            if len(ev) > char_limit: ev = ev[:char_limit] + "..."
            meta = self.source_meta.get(sid, {})
            title = meta.get("title", "")
            prefix = f"[{sid} 《{title}》] " if title else f"[{sid}] "
            lines.append(prefix + ev)
        return lines

    def get_temp_hint(self, canonical_id: str) -> str:
        hints = set()
        for m in self.mention_index.get(canonical_id, [])[:50]:
            ev = m.get("evidence_text", "")
            for m2 in re.finditer(r'(康熙|乾隆|雍正|嘉慶|道光|咸豐|同治|光緒|宣德|正德|天曆|元統|至正|洪武|永樂|萬曆|順治|宣統)(\d{1,2})?年', ev):
                hints.add(m2.group(0))
        return ", ".join(sorted(hints)[:5]) if hints else ""


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 1 — Rule Engine
# ═══════════════════════════════════════════════════════════════════════════════
class RuleEngine:
    """高置信规则自动处理：异体字/繁简/换行/已知别名。"""

    SKIP_AUTO_MERGE_TYPES = {"Temple", "Person"}

    SIMP2TRAD = {
        "庙": "廟", "宫": "宮", "后": "後", "妈": "媽", "爷": "爺", "将": "將", "军": "軍",
        "龙": "龍", "风": "風", "灵": "靈", "济": "濟", "护": "護", "国": "國", "广": "廣",
        "应": "應", "圣": "聖", "纯": "純", "顺": "順", "尔": "爾", "铁": "鐵", "丝": "絲",
        "头": "頭", "关": "關", "台": "臺", "湾": "灣", "厦": "廈", "苏": "蘇", "宁": "寧",
        "县": "縣", "浙": "浙", "汇": "匯", "处": "處", "庄": "莊", "阳": "陽", "阴": "陰",
        "卫": "衛", "丽": "麗", "盐": "鹽", "沟": "溝", "坝": "壩", "桥": "橋", "门": "門",
        "宝": "寶", "冈": "岡", "滨": "濱",
    }

    def __init__(self, audit: AuditTrail, context_builder: ContextBuilder):
        self.audit = audit; self.ctx = context_builder
        self.rules = {} if not RULES_PATH.exists() else read_json(RULES_PATH)

    def run(self, entities: List[Dict]) -> Dict[str, str]:
        print(f"\n{'='*60}\n  Phase 1: Rule Engine\n{'='*60}")
        entities = effective_candidates(entities, retirement_index(entities))
        merge_map: Dict[str, str] = {}
        entities_by_id = {e["canonical_id"]: e for e in entities}
        lb_count = self._process_linebreak_variants(entities, entities_by_id, merge_map)
        alias_count = self._process_known_aliases(entities_by_id, merge_map)
        print(f"  Auto-merge (linebreak/variant): {lb_count}")
        print(f"  Auto-merge (known aliases):     {alias_count}")
        print(f"  Total auto-merge:                {lb_count + alias_count}")
        return merge_map

    def _normalize_name(self, s: str) -> str:
        s = nfkc(s)
        s = s.replace("\n", "").replace("\r", "").replace(" ", "").replace("　", "")
        return "".join(self.SIMP2TRAD.get(ch, ch) for ch in s)

    def _process_linebreak_variants(self, entities, entities_by_id, merge_map) -> int:
        count = 0
        groups: Dict[Tuple[str, str], List[Dict]] = defaultdict(list)
        for e in entities:
            nname = self._normalize_name(e["primary_name"])
            groups[(e["entity_type"], nname)].append(e)
        for (etype, nname), group in groups.items():
            if len(group) < 2: continue
            names = {e["primary_name"] for e in group}
            if len(names) < 2: continue
            if etype in self.SKIP_AUTO_MERGE_TYPES: continue
            group.sort(key=lambda e: -e["source_count"])
            primary = group[0]
            for e in group[1:]:
                if e["canonical_id"] in merge_map: continue
                merge_map[e["canonical_id"]] = primary["canonical_id"]
                self.audit.record(
                    action_type="auto_merge",
                    entity_ids=[primary["canonical_id"], e["canonical_id"]],
                    entity_type=etype, phase="rule_engine",
                    method="rule_linebreak_normalized", confidence=0.98,
                    reasoning=f"归一化后名称相同: '{e['primary_name']}' -> '{nname}' = '{primary['primary_name']}' -> '{nname}'",
                    evidence={"normalized_name": nname, "original_names": list(names)},
                    before_state={"deprecated": e, "primary": primary}, reviewer="rule_engine")
                self.audit.record_merge_map(e["canonical_id"], primary["canonical_id"],
                                            f"AUD_{self.audit._counter:06d}")
                count += 1
        return count

    def _process_known_aliases(self, entities_by_id, merge_map) -> int:
        count = 0
        for etype_key in ["deity", "temple", "location"]:
            type_rules = self.rules.get(etype_key, {})
            known_aliases = type_rules.get("known_aliases", [])
            for entry in known_aliases:
                canon_name = entry.get("canonical_name", "")
                canon_norm = self._normalize_name(canon_name)
                canon_entity = None
                for eid, e in entities_by_id.items():
                    if self._normalize_name(e["primary_name"]) == canon_norm and e["entity_type"].lower() == etype_key:
                        canon_entity = e; break
                if not canon_entity: continue
                for alias in entry.get("aliases", []):
                    alias_norm = self._normalize_name(alias)
                    for eid, e in entities_by_id.items():
                        if eid == canon_entity["canonical_id"]: continue
                        if e["entity_type"].lower() != etype_key: continue
                        if self._normalize_name(e["primary_name"]) == alias_norm:
                            if eid in merge_map: continue
                            merge_map[eid] = canon_entity["canonical_id"]
                            self.audit.record(
                                action_type="auto_merge",
                                entity_ids=[canon_entity["canonical_id"], eid],
                                entity_type=e["entity_type"], phase="rule_engine",
                                method="rule_known_alias", confidence=0.95,
                                reasoning=f"已知别名: {canon_name} 的别名包含 {alias}. {entry.get('note','')}",
                                evidence={"rule_entry": entry}, reviewer="rule_engine")
                            self.audit.record_merge_map(eid, canon_entity["canonical_id"],
                                                        f"AUD_{self.audit._counter:06d}")
                            count += 1
        return count


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 2 — PairwiseDisambiguator (base) + TempleDisambiguator + PersonDisambiguator
# ═══════════════════════════════════════════════════════════════════════════════

class PairwiseDisambiguator:
    """Mention-level 两两比对 + 并查集聚类框架。
    Subclasses override: _extract_source_features, _build_pair_prompt, system_prompt, entity_type.
    """

    def __init__(self, ctx: ContextBuilder, audit: AuditTrail, api_key: str,
                 model: str, base_url: str, temperature: float = 0,
                 max_tokens: int = 4096, timeout: int = 120,
                 max_retries: int = 3, retry_sleep: int = 10,
                 auto_confidence: float = 0.85, llm_confidence_min: float = 0.45,
                 delay_between: float = 1.0, anchor_threshold: int = 10):
        self.ctx = ctx; self.audit = audit; self.api_key = api_key
        self.model = model; self.base_url = base_url
        self.temperature = temperature; self.max_tokens = max_tokens
        self.timeout = timeout; self.max_retries = max_retries
        self.retry_sleep = retry_sleep
        self.auto_confidence = auto_confidence
        self.llm_confidence_min = llm_confidence_min
        self.delay_between = delay_between
        self.anchor_threshold = anchor_threshold
        self.simp2trad = {
            "庙": "廟", "龙": "龍", "国": "國", "门": "門", "风": "風", "顺": "順", "圣": "聖",
            "宫": "宮", "关": "關", "帝": "帝", "对": "對", "联": "聯", "万": "萬",
            "与": "與", "经": "經", "书": "書", "画": "畫", "兴": "興", "体": "體", "灵": "靈",
            "显": "顯", "济": "濟", "护": "護", "运": "運", "启": "啟", "厉": "厲", "广": "廣",
            "东": "東", "号": "號", "郑": "鄭", "发": "發", "汇": "匯",
            "台": "臺", "卫": "衛", "县": "縣", "厅": "廳",
            "处": "處", "据": "據", "变": "變", "乐": "樂", "楼": "樓",
            "阁": "閣", "祠": "祠", "妈": "媽", "祖": "祖",
        }

    @property
    def entity_type(self) -> str: raise NotImplementedError

    @property
    def system_prompt(self) -> str: raise NotImplementedError

    def _extract_source_features(self, source_id: str, canonical_id: str,
                                  name: str, mention_count: int) -> Dict[str, Any]:
        raise NotImplementedError

    def _build_pair_prompt(self, name: str, info_a: Dict, info_b: Dict) -> str:
        raise NotImplementedError

    def _call_llm(self, messages: List[Dict]) -> str:
        url = self.base_url.rstrip("/") + "/v1/chat/completions"
        body = {"model": self.model, "messages": messages, "temperature": self.temperature,
                "top_p": 1, "max_tokens": self.max_tokens, "stream": False}
        body["thinking"] = {"type": "disabled"}
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(self.max_retries + 1):
            try:
                req = urllib.request.Request(url, data=payload,
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}, method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < self.max_retries: time.sleep(self.retry_sleep * (2 ** attempt)); continue
                if e.code >= 500 and attempt < self.max_retries: time.sleep(self.retry_sleep * (2 ** attempt)); continue
                raise RuntimeError(f"HTTP {e.code}")
            except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError) as ex:
                if attempt < self.max_retries: time.sleep(self.retry_sleep * (2 ** attempt)); continue
                raise RuntimeError(f"Network: {ex}")

    def _compare_pair(self, name: str, info_a: Dict, info_b: Dict) -> Optional[Dict]:
        prompt = self._build_pair_prompt(name, info_a, info_b)
        messages = [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": prompt}]
        try:
            raw = self._call_llm(messages)
            result = parse_json_response(raw)
            if result and isinstance(result, dict) and "are_same" in result:
                result.setdefault("confidence", 0.5); result.setdefault("reasoning", "")
                return result
            return None
        except Exception as e:
            print(f"    LLM error: {e}"); return None

    def _collect_source_units(self, entities: List[Dict]) -> List[Dict]:
        by_source: Dict[str, List[tuple]] = defaultdict(list)
        for e in entities:
            cid = e["canonical_id"]
            for m in self.ctx.mention_index.get(cid, []):
                sid = m.get("source_id", "")
                if sid: by_source[sid].append((cid, m))
        units = []
        for sid, mlist in sorted(by_source.items()):
            cids = list(set(c[0] for c in mlist))
            best_evidence = ""
            for _, m in mlist:
                ev = m.get("evidence_text", "")
                if len(ev) > len(best_evidence): best_evidence = ev
            meta = self.ctx.source_meta.get(sid, {})
            units.append({
                "source_id": sid, "canonical_ids": cids,
                "title": meta.get("title", ""), "entry_no": str(meta.get("entry_no", "")),
                "evidence_text": best_evidence, "mention_count": len(mlist),
            })
        return units

    def _build_same_name_groups(self, entities: List[Dict], merge_map: Dict[str, str]) -> List[Dict]:
        merged_out = set(merge_map.keys()) | retirement_index(entities)
        candidates = [e for e in entities
                      if e["entity_type"] == self.entity_type
                      and e.get("source_count", 0) >= 2
                      and e["canonical_id"] not in merged_out]
        groups: Dict[str, List[Dict]] = defaultdict(list)
        for e in candidates:
            nname = normalize_name(e["primary_name"], self.simp2trad)
            groups[nname].append(e)
        result = []
        for nname, lst in groups.items():
            lst.sort(key=lambda e: e.get("source_count", 0), reverse=True)
            source_units = self._collect_source_units(lst)
            total_sources = len(source_units)
            if total_sources < 2: continue
            result.append({"name": lst[0]["primary_name"], "normalized_name": nname,
                           "entities": lst, "source_units": source_units})
        return result

    def _cluster_sources(self, group: Dict, processed_ids: set) -> List[List[int]]:
        units = group["source_units"]; name = group["name"]; n = len(units)
        if n == 1: return [[0]]
        uf = UnionFind(n); pair_count = 0
        features = []
        for u in units:
            cid = u["canonical_ids"][0] if u["canonical_ids"] else ""
            features.append(self._extract_source_features(u["source_id"], cid, name, u["mention_count"]))
        indexed = list(enumerate(units))
        indexed.sort(key=lambda x: -len(x[1].get("evidence_text", "")))

        if n <= self.anchor_threshold:
            for i in range(n):
                for j in range(i + 1, n):
                    if uf.connected(i, j): continue
                    pair_count += 1
                    si, sj = units[i]["source_id"], units[j]["source_id"]
                    result = self._compare_pair(name, features[i], features[j])
                    if result and result.get("are_same"):
                        uf.union(i, j)
                        print(f"    [{pair_count}] MATCH: {si} <-> {sj} conf={result.get('confidence','?')}")
                    elif result:
                        print(f"    [{pair_count}] DIFF:  {si} <-> {sj} conf={result.get('confidence','?')}")
                    else:
                        print(f"    [{pair_count}] ERROR: {si} <-> {sj}")
                    time.sleep(self.delay_between)
        else:
            k = min(max(3, self.anchor_threshold // 2), n)
            anchor_indices = [idx for idx, _ in indexed[:k]]
            non_anchor = [idx for idx, _ in indexed[k:]]
            matched: set = set()
            for ai in anchor_indices:
                for ni in non_anchor:
                    if uf.connected(ai, ni): continue
                    pair_count += 1
                    si, sj = units[ai]["source_id"], units[ni]["source_id"]
                    result = self._compare_pair(name, features[ai], features[ni])
                    if result and result.get("are_same"):
                        uf.union(ai, ni); matched.add(ni)
                        print(f"    [{pair_count}] ANCHOR-MATCH: {si} <-> {sj} conf={result.get('confidence','?')}")
                    elif result:
                        print(f"    [{pair_count}] ANCHOR-DIFF:  {si} <-> {sj} conf={result.get('confidence','?')}")
                    time.sleep(self.delay_between)
            unmatched = [ni for ni in non_anchor if ni not in matched]
            for x in range(len(unmatched)):
                for y in range(x + 1, len(unmatched)):
                    ui, uj = unmatched[x], unmatched[y]
                    if uf.connected(ui, uj): continue
                    pair_count += 1
                    result = self._compare_pair(name, features[ui], features[uj])
                    if result and result.get("are_same"):
                        uf.union(ui, uj)
                        print(f"    [{pair_count}] UNMATCHED-MATCH: {units[ui]['source_id']} <-> {units[uj]['source_id']}")
        return uf.components()

    def _record_results(self, group: Dict, source_clusters: List[List[int]]) -> None:
        name = group["name"]; units = group["source_units"]
        entities = group["entities"]; primary_cid = entities[0]["canonical_id"]
        if len(source_clusters) == 1:
            self.audit.record(
                action_type="reject", entity_ids=[primary_cid], entity_type=self.entity_type,
                phase="same_name_verify", method="llm_pairwise", confidence=0.95,
                reasoning=f"LLM source-level pairwise: 同名「{name}」的全部 {len(units)} 个文献来源指向同一实体",
                evidence={"group_name": name, "total_sources": len(units), "all_consistent": True},
                reviewer="llm_deepseek_v4", status="executed")
        else:
            for ci, cluster in enumerate(source_clusters):
                source_ids = [units[idx]["source_id"] for idx in cluster]
                location_hint = ""
                for idx in cluster:
                    ev = units[idx].get("evidence_text", "")[:80]
                    if ev: location_hint = ev; break
                reason = (f"LLM source-level pairwise: 同名「{name}」拆分为 {len(source_clusters)} 个实体。"
                          f"聚类{ci+1}（{len(cluster)}个来源）: {', '.join(source_ids[:5])}..."
                          if len(source_ids) > 5 else
                          f"聚类{ci+1}（{len(cluster)}个来源）: {', '.join(source_ids)}")
                self.audit.record(
                    action_type="auto_split", entity_ids=[primary_cid], entity_type=self.entity_type,
                    phase="same_name_verify", method="llm_pairwise", confidence=0.95,
                    reasoning=reason,
                    evidence={"group_name": name, "total_sources": len(units),
                              "total_clusters": len(source_clusters), "cluster_id": ci + 1,
                              "cluster_size": len(cluster), "cluster_source_ids": source_ids,
                              "sample_evidence": location_hint},
                    reviewer="llm_deepseek_v4", status="executed")

    def run(self, entities: List[Dict], merge_map: Dict[str, str]) -> Dict[str, int]:
        groups = self._build_same_name_groups(entities, merge_map)
        print(f"\n  [{self.entity_type}] Same-name groups to cluster: {len(groups)}")
        processed_ids = self.audit.get_processed_ids(phase="same_name_verify")
        total_sources = 0; total_splits = 0; total_consistent = 0
        for gi, group in enumerate(groups):
            name = group["name"]; n_entities = len(group["entities"])
            n_sources = len(group["source_units"])
            total_mentions = sum(e.get("source_evidence_count", 0) for e in group["entities"])
            print(f"\n  [{gi+1}/{len(groups)}] {name} ({n_entities} entities, "
                  f"{n_sources} sources, {total_mentions} mentions)")
            before = self.audit._counter
            primary_cid = group["entities"][0]["canonical_id"]
            if primary_cid in processed_ids:
                print(f"    → already processed, skip"); continue
            source_clusters = self._cluster_sources(group, processed_ids)
            self._record_results(group, source_clusters)
            after = self.audit._counter
            total_sources += n_sources
            if len(source_clusters) > 1: total_splits += 1
            else: total_consistent += 1
            print(f"    → {len(source_clusters)} cluster(s), {after - before} audit records")
        return {"groups": len(groups), "total_sources": total_sources,
                "total_splits": total_splits, "total_consistent": total_consistent}


# ── TempleDisambiguator ─────────────────────────────────────────────────────────
class TempleDisambiguator(PairwiseDisambiguator):
    LOCATION_PATTERNS = [
        re.compile(r'([一-鿿]{1,6}(?:省|府|州|縣|县|廳|厅|郡|路|衛|卫|司|鎮|镇|鄉|乡|里|都|圖|图|保|甲|村|庄|莊))'),
        re.compile(r'([一-鿿]{1,4}(?:港|口|灣|湾|澳|嶼|屿|島|岛|山|海|河|江|湖|溪|浦|渡|津|塘|橋|桥|門|门|關|关|隘|嶺|岭|峰|洋))'),
        re.compile(r'(福建|廣東|广东|浙江|江蘇|江苏|安徽|江西|湖南|湖北|河南|河北|山東|山东|山西|陝西|陕西|四川|雲南|云南|貴州|贵州|臺灣|台灣|台湾|琉球|遼東|辽东|江南)'),
        re.compile(r'(湄洲|泉州|漳州|福州|興化|莆田|廈門|厦门|寧波|宁波|杭州|蘇州|苏州|揚州|扬州|天津|大沽|鹿港|鹿仔港|鹿耳門|臺南|台南|臺北|台北|淡水|基隆|打狗|鳳山|清江浦|清口|惠安|南臺|南台|蓋平|錦縣|復州|寧海|海寧|海宁|嘉義|嘉义|彰化|定海|甬東|甬东|閩縣|闽县|長樂|长乐|廣石|广石|怡山院)'),
        re.compile(r'([一-鿿]{2,6}(?:海口|城內|城外|東門|西門|南門|北門|東關|西關|南關|北關))'),
    ]
    DEITY_PATTERNS = [
        re.compile(r'(天后|天妃|媽祖|妈祖|海神|河神|風神|風神|關帝|關帝|龍王|龍王|城隍|文廟|孔子|觀音|觀音|保生大帝|清水祖師|王爺)'),
    ]
    ERA_PATTERN = re.compile(r'(康熙|乾隆|雍正|嘉慶|道光|咸豐|同治|光緒|宣德|正德|天曆|元統|至正|洪武|永樂|萬曆|順治|宣統)(\d{1,2})?年')
    DYNASTY_PATTERN = re.compile(r'(宋|元|明|清|唐|漢|隋|晉|魏|周|秦|遼|金|夏|商)')

    @property
    def entity_type(self) -> str: return "Temple"

    @property
    def system_prompt(self) -> str:
        return ("你是妈祖文化与历史地理研究专家。判断两处文献中提到的同名宫庙是否指向同一座实体建筑。\n\n"
                "判断维度：\n1. 地理位置是否一致（考虑地名简称/别称/历史沿革）\n2. 祭祀主神是否相同\n"
                "3. 是否在同一工程/修建/赐匾/祭祀事件中被提及\n4. 时代是否相容\n\n"
                "注意：同名宫庙遍布各地，名称相同不代表同一实体。上下文不足时倾向保守（判定为不同实体）。\n\n"
                "严格按要求的 JSON 格式输出，不要添加额外说明。")

    def _extract_source_features(self, source_id, canonical_id, name, mention_count) -> Dict[str, Any]:
        evidence = ""; title = ""
        if canonical_id:
            for m in self.ctx.mention_index.get(canonical_id, []):
                if m.get("source_id") == source_id: evidence = m.get("evidence_text", ""); break
        meta = self.ctx.source_meta.get(source_id, {})
        title = meta.get("title", "")
        locations: List[str] = []
        for pat in self.LOCATION_PATTERNS:
            for m in pat.findall(evidence):
                if isinstance(m, tuple): m = m[0]
                if m and m not in locations and len(m) >= 2: locations.append(m)
            if len(locations) >= 6: break
        for pat in self.LOCATION_PATTERNS:
            for m in pat.findall(title):
                if isinstance(m, tuple): m = m[0]
                if m and m not in locations and len(m) >= 2: locations.append(m)
        deities: List[str] = []
        deity_raw = ""
        if canonical_id:
            entity_meta = self.ctx.entity_meta.get(canonical_id, {})
            props = entity_meta.get("canonical_properties", {}) or {}
            deity_raw = props.get("deity_raw", "") or ""
        if deity_raw: deities.append(deity_raw)
        for pat in self.DEITY_PATTERNS:
            for m in pat.findall(evidence):
                if m and m not in deities: deities.append(m)
        eras: List[str] = []
        for m in self.ERA_PATTERN.findall(evidence):
            era = m[0] + (m[1] + "年" if m[1] else "")
            if era not in eras: eras.append(era)
        dynasties: List[str] = []
        for m in self.DYNASTY_PATTERN.findall(evidence):
            if m and m not in dynasties: dynasties.append(m)
        return {"source_id": source_id, "title": title, "evidence_text": evidence[:400],
                "locations": locations[:6], "deities": deities[:4],
                "eras": eras[:4], "dynasties": dynasties[:3], "mention_count": mention_count}

    def _build_pair_prompt(self, name, info_a, info_b) -> str:
        parts = [f"两处文献中均提到宫庙名称「{name}」，判断是否指向同一座实体庙宇。", "",
                 "═══════════════════════════════════════",
                 f"【文献 A】{info_a['source_id']} 《{info_a.get('title','')}》",
                 f"地点线索: {', '.join(info_a['locations']) if info_a.get('locations') else '无'}",
                 f"主神线索: {', '.join(info_a['deities']) if info_a.get('deities') else '无'}",
                 f"时代线索: {', '.join(info_a.get('dynasties',[]))} {', '.join(info_a.get('eras',[]))}",
                 f"上下文: {info_a.get('evidence_text','')}", "",
                 "═══════════════════════════════════════",
                 f"【文献 B】{info_b['source_id']} 《{info_b.get('title','')}》",
                 f"地点线索: {', '.join(info_b['locations']) if info_b.get('locations') else '无'}",
                 f"主神线索: {', '.join(info_b['deities']) if info_b.get('deities') else '无'}",
                 f"时代线索: {', '.join(info_b.get('dynasties',[]))} {', '.join(info_b.get('eras',[]))}",
                 f"上下文: {info_b.get('evidence_text','')}", "",
                 "═══════════════════════════════════════",
                 "请综合地理位置、祭祀主神、时代背景进行判断。",
                 '输出 JSON：{"are_same": true/false, "confidence": 0.0~1.0, "reasoning": "..."}']
        return "\n".join(parts)


# ── PersonDisambiguator ──────────────────────────────────────────────────────────
class PersonDisambiguator(PairwiseDisambiguator):
    DYNASTY_PATTERN = re.compile(r'(宋|元|明|清|唐|漢|隋|晉|魏|周|秦|遼|金|夏|商|五代|三國)')
    ERA_PATTERN = re.compile(r'(康熙|乾隆|雍正|嘉慶|道光|咸豐|同治|光緒|宣德|正德|天曆|元統|'
                             r'至正|洪武|永樂|萬曆|順治|宣統)(\d{1,2})?年')
    TITLE_PATTERNS = [
        re.compile(r'(欽差|正使|副使|太監|尚書|侍郎|大學士|'
                   r'巡撫|總督|知府|知州|知縣|指揮|將軍|都統|提督|總兵|參將|'
                   r'游擊|守備|千總|把總|郎中|員外郎|主事|中書|侍讀|'
                   r'御史|給事中|布政使|按察使|學政|總兵官|水師|陸路|督標|撫標|提標|鎮標)'),
        re.compile(r'(敕撰|奉敕|奉旨|上諭|奏摺|題本|咨文|移會|監修|纂修|編修|檢討)'),
        re.compile(r'(進士|舉人|貢生|監生|生員|狀元|榜眼|探花)'),
    ]
    ROLE_KEYWORDS = ["册封琉球", "出使", "諭祭", "督工", "監造", "興建",
                     "靖海", "平叛", "征討", "鎮守", "巡視", "勘察",
                     "書丹", "篆額", "撰文", "題記", "作序", "跋"]

    @property
    def entity_type(self) -> str: return "Person"

    @property
    def system_prompt(self) -> str:
        return ("你是中国历史文献与人物传记研究专家。判断两处文献中出现的同名人物是否指向同一位历史人物。\n\n"
                "判断维度：\n1. 朝代/时代是否相同或相容（跨朝代必定不同人）\n2. 官职/身份是否相容（可升迁/调任）\n"
                "3. 是否出现在同一事件/同一批文献中\n4. 社会关系网络是否重叠\n\n"
                "注意：同一人官职随时间升迁是正常的；只凭名称相同无其他信号→保守判定为不同人。\n\n"
                "严格按要求的 JSON 格式输出，不要添加额外说明。")

    def _extract_source_features(self, source_id, canonical_id, name, mention_count) -> Dict[str, Any]:
        evidence = ""; title = ""
        if canonical_id:
            for m in self.ctx.mention_index.get(canonical_id, []):
                if m.get("source_id") == source_id: evidence = m.get("evidence_text", ""); break
        meta = self.ctx.source_meta.get(source_id, {})
        title = meta.get("title", "")
        prop_dynasty = ""; prop_roles = []
        if canonical_id:
            entity_meta = self.ctx.entity_meta.get(canonical_id, {})
            props = entity_meta.get("canonical_properties", {}) or {}
            prop_dynasty = props.get("dynasty_or_era", "") or ""
            rl = props.get("role_or_title_list", []) or []
            prop_roles = [rl] if isinstance(rl, str) else rl
        dynasties: List[str] = []
        for m in self.DYNASTY_PATTERN.findall(evidence):
            if m and m not in dynasties: dynasties.append(m)
        eras: List[str] = []
        for m in self.ERA_PATTERN.findall(evidence):
            era = m[0] + (m[1] + "年" if m[1] else "")
            if era not in eras: eras.append(era)
        titles: List[str] = []
        for pat in self.TITLE_PATTERNS:
            for m in pat.findall(evidence):
                if m and m not in titles: titles.append(m)
            if len(titles) >= 6: break
        roles: List[str] = []
        for kw in self.ROLE_KEYWORDS:
            if kw in evidence and kw not in roles: roles.append(kw)
        for kw in self.ROLE_KEYWORDS:
            if kw in title and kw not in roles: roles.append(kw)
        return {"source_id": source_id, "title": title, "evidence_text": evidence[:400],
                "prop_dynasty": prop_dynasty, "prop_roles": prop_roles,
                "dynasties": dynasties[:4], "eras": eras[:4],
                "titles": titles[:6], "roles": roles[:4], "mention_count": mention_count}

    def _build_pair_prompt(self, name, info_a, info_b) -> str:
        parts = [f"两处文献中均提到人物「{name}」，判断是否指向同一位历史人物。", "",
                 "═══════════════════════════════════════",
                 f"【文献 A】{info_a['source_id']} 《{info_a.get('title','')}》"]
        if info_a.get("prop_dynasty"): parts.append(f"已标注朝代: {info_a['prop_dynasty']}")
        if info_a.get("prop_roles"): parts.append(f"已标注身份: {', '.join(info_a['prop_roles'])}")
        parts += [f"朝代线索: {', '.join(info_a['dynasties']) if info_a.get('dynasties') else '无'}",
                  f"年号线索: {', '.join(info_a['eras']) if info_a.get('eras') else '无'}",
                  f"官职线索: {', '.join(info_a['titles']) if info_a.get('titles') else '无'}",
                  f"角色线索: {', '.join(info_a['roles']) if info_a.get('roles') else '无'}",
                  f"上下文: {info_a.get('evidence_text','')}", "",
                  "═══════════════════════════════════════",
                  f"【文献 B】{info_b['source_id']} 《{info_b.get('title','')}》"]
        if info_b.get("prop_dynasty"): parts.append(f"已标注朝代: {info_b['prop_dynasty']}")
        if info_b.get("prop_roles"): parts.append(f"已标注身份: {', '.join(info_b['prop_roles'])}")
        parts += [f"朝代线索: {', '.join(info_b['dynasties']) if info_b.get('dynasties') else '无'}",
                  f"年号线索: {', '.join(info_b['eras']) if info_b.get('eras') else '无'}",
                  f"官职线索: {', '.join(info_b['titles']) if info_b.get('titles') else '无'}",
                  f"角色线索: {', '.join(info_b['roles']) if info_b.get('roles') else '无'}",
                  f"上下文: {info_b.get('evidence_text','')}", "",
                  "═══════════════════════════════════════",
                  "请综合朝代、官职、社会关系进行判断。",
                  '输出 JSON：{"are_same": true/false, "confidence": 0.0~1.0, "reasoning": "..."}']
        return "\n".join(parts)


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 3 — Diff-name Matching
# ═══════════════════════════════════════════════════════════════════════════════

def _diff_name_prompt(batch: List[Dict], ctx: ContextBuilder) -> str:
    lines = [f"判断以下 {len(batch)} 对实体是否指向同一真实世界实体：\n"]
    for i, p in enumerate(batch, 1):
        ctx_a = ctx.get_contexts(p["entity_a_id"], CONFIG["context_max_per_entity"], CONFIG["context_char_limit"])
        ctx_b = ctx.get_contexts(p["entity_b_id"], CONFIG["context_max_per_entity"], CONFIG["context_char_limit"])
        lines.append(f"--- pair {i} ---")
        lines.append(f"type: {p['entity_type']}")
        lines.append(f"Entity A: {p['entity_a_name']} ({p['entity_a_id']}), {len(ctx_a)} contexts:")
        for j, c in enumerate(ctx_a, 1): lines.append(f"  [{j}] {c}")
        lines.append(f"Entity B: {p['entity_b_name']} ({p['entity_b_id']}), {len(ctx_b)} contexts:")
        for j, c in enumerate(ctx_b, 1): lines.append(f"  [{j}] {c}")
        lines.append("")
    lines.append('Output JSON array: [{"pair_index":1,"are_same":true,"confidence":0.92,"reasoning":"..."},...]')
    return "\n".join(lines)


def run_phase3_diff_name(ctx: ContextBuilder, audit: AuditTrail, api_key: str,
                         merge_map: Dict[str, str]):
    """Phase 3: LLM 批处理异名候选对匹配。"""
    print(f"\n{'='*60}\n  PHASE 3: DIFF-NAME MATCHING\n{'='*60}")

    all_pairs = read_jsonl(CANDIDATES_PATH)
    retired = retirement_index(read_jsonl(CANONICAL_PATH))
    all_pairs = [p for p in all_pairs if p["entity_a_id"] not in retired and p["entity_b_id"] not in retired]
    print(f"  Candidate pairs loaded: {len(all_pairs)}")

    target_types = CONFIG["diff_name_types"]
    auto_thresh = CONFIG["auto_confidence"]
    llm_min = CONFIG["llm_confidence_min"]

    processed = audit.get_processed_ids(phase="diff_name_match")
    print(f"  Already processed: {len(processed)}")

    pairs = [p for p in all_pairs
             if p["entity_type"] in target_types
             and p["entity_a_id"] not in merge_map
             and p["entity_b_id"] not in merge_map
             and p.get("pair_id", f"{p['entity_a_id']}_{p['entity_b_id']}") not in processed]

    auto_pairs = [p for p in pairs if p.get("confidence", 0) >= auto_thresh]
    llm_pairs = [p for p in pairs if llm_min <= p.get("confidence", 0) < auto_thresh]
    human_pairs = [p for p in pairs if p.get("confidence", 0) < llm_min]

    print(f"\n  Auto-execute (>= {auto_thresh}): {len(auto_pairs)}")
    print(f"  LLM review ({llm_min}-{auto_thresh}): {len(llm_pairs)}")
    print(f"  Human review (< {llm_min}): {len(human_pairs)}")

    # Phase 3a: Auto-execute
    print(f"\n  --- Phase 3a: Auto-merge ({len(auto_pairs)} pairs) ---")
    for p in auto_pairs:
        aid = audit.record(
            action_type="auto_merge", entity_ids=[p["entity_a_id"], p["entity_b_id"]],
            entity_type=p["entity_type"], phase="diff_name_match",
            method=f"rule_{p.get('match_method','unknown')}",
            confidence=p.get("confidence"), reasoning=p.get("reasoning", ""),
            evidence={"candidate_pair": p}, reviewer="rule_engine", status="executed")
        audit.record_merge_map(p["entity_b_id"], p["entity_a_id"], aid)
        merge_map[p["entity_b_id"]] = p["entity_a_id"]
    print(f"  Auto-merged: {len(auto_pairs)}")

    # Phase 3b: LLM Review
    print(f"\n  --- Phase 3b: LLM Review ({len(llm_pairs)} pairs) ---")
    batch_size = CONFIG["diff_name_batch_size"]
    total_batches = (len(llm_pairs) + batch_size - 1) // batch_size
    llm_merge_count = 0; llm_reject_count = 0; results = []
    start_time = time.time()

    for batch_idx in range(0, len(llm_pairs), batch_size):
        batch = llm_pairs[batch_idx:batch_idx + batch_size]
        bn = batch_idx // batch_size + 1
        prompt = _diff_name_prompt(batch, ctx)
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
        nc = sum(len(m["content"]) for m in messages)
        elapsed = time.time() - start_time
        eta = (elapsed / max(bn, 1)) * (total_batches - bn) if bn > 0 else 0
        print(f"  [batch {bn}/{total_batches}] {len(batch)} pairs, ~{int(nc/1.5)} tokens, "
              f"elapsed={elapsed:.0f}s, eta={eta:.0f}s")

        try:
            raw = call_llm(messages, api_key)
            parsed = parse_json_response(raw)
        except Exception as e:
            print(f"    [ERROR] {e}"); parsed = []
        if not isinstance(parsed, list): parsed = []

        for i, pair in enumerate(batch):
            item = parsed[i] if i < len(parsed) else {}
            are_same = item.get("are_same"); llm_conf = item.get("confidence")
            reasoning = item.get("reasoning", "")
            if are_same and llm_conf and llm_conf >= auto_thresh:
                aid = audit.record(
                    action_type="merge", entity_ids=[pair["entity_a_id"], pair["entity_b_id"]],
                    entity_type=pair["entity_type"], phase="diff_name_match",
                    method="llm_context", confidence=llm_conf, reasoning=reasoning,
                    evidence={"candidate_pair": pair}, reviewer="llm_deepseek_v4", status="executed")
                audit.record_merge_map(pair["entity_b_id"], pair["entity_a_id"], aid)
                merge_map[pair["entity_b_id"]] = pair["entity_a_id"]
                llm_merge_count += 1
            elif are_same is False and llm_conf and llm_conf >= auto_thresh:
                audit.record(
                    action_type="reject", entity_ids=[pair["entity_a_id"], pair["entity_b_id"]],
                    entity_type=pair["entity_type"], phase="diff_name_match",
                    method="llm_context", confidence=llm_conf, reasoning=reasoning,
                    evidence={"candidate_pair": pair}, reviewer="llm_deepseek_v4", status="executed")
                llm_reject_count += 1
            else:
                audit.record(
                    action_type="merge" if are_same else "reject",
                    entity_ids=[pair["entity_a_id"], pair["entity_b_id"]],
                    entity_type=pair["entity_type"], phase="diff_name_match",
                    method="llm_context", confidence=llm_conf, reasoning=reasoning,
                    evidence={"candidate_pair": pair}, reviewer="llm_deepseek_v4", status="pending")
            results.append({"pair_index": i, "entity_type": pair["entity_type"],
                            "entity_a": pair["entity_a_name"], "entity_b": pair["entity_b_name"],
                            "are_same": are_same, "confidence": llm_conf, "reasoning": reasoning})
        if batch_idx + batch_size < len(llm_pairs):
            time.sleep(CONFIG.get("delay_between_batches", 2))

    print(f"\n  LLM merges: {llm_merge_count}, LLM rejects: {llm_reject_count}, "
          f"low-conf pending: {len(llm_pairs) - llm_merge_count - llm_reject_count}")

    # Phase 3c: Human Review Queue
    print(f"\n  --- Phase 3c: Human Review Queue ({len(human_pairs)} pairs) ---")
    if human_pairs:
        csv_write(human_pairs, OUTPUT_DIR / "human_review_queue_phase3.csv",
                  ["pair_id", "entity_type", "entity_a_id", "entity_a_name",
                   "entity_b_id", "entity_b_name", "match_method", "confidence", "reasoning"])
        print(f"  Written to: human_review_queue_phase3.csv")

    elapsed = time.time() - start_time
    print(f"\n  PHASE 3 COMPLETE ({elapsed:.0f}s / {elapsed/60:.1f}m)")
    print(f"  Auto-merged: {len(auto_pairs)}, LLM merged: {llm_merge_count}, "
          f"LLM rejected: {llm_reject_count}, Human queue: {len(human_pairs)}")
    return results


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 4-6 — Human Review + Apply + Report
# ═══════════════════════════════════════════════════════════════════════════════

def run_phase456(audit: AuditTrail):
    """Phase 4 (human review queue) + Phase 5 (apply to canonical) + Phase 6 (report)."""

    # ── Phase 4: Human Review Queue ──
    print(f"\n{'='*60}\n  PHASE 4: HUMAN REVIEW QUEUE\n{'='*60}")
    audit_path = AUDIT_DIR / "disambiguation_audit.jsonl"
    pending = []
    with open(audit_path, encoding="utf-8") as f:
        for line in f:
            if not line.strip(): continue
            rec = json.loads(line)
            if rec.get("status") == "pending": pending.append(rec)
    print(f"  Pending records: {len(pending)}")
    if pending:
        fields = ["action_id", "action_type", "entity_type", "entity_ids", "phase",
                  "method", "confidence", "reasoning", "reviewer", "created_at", "status"]
        csv_write(pending, OUTPUT_DIR / "human_review_queue.csv", fields)
        print(f"  Queue CSV: {OUTPUT_DIR / 'human_review_queue.csv'}")
    else:
        print("  Nothing to review — all records are executed.")

    # ── Phase 5: Apply to Canonical ──
    print(f"\n{'='*60}\n  PHASE 5: APPLY TO CANONICAL LAYER\n{'='*60}")

    executed_actions = []
    with open(audit_path, encoding="utf-8") as f:
        for line in f:
            if not line.strip(): continue
            rec = json.loads(line)
            if rec.get("status") == "executed": executed_actions.append(rec)

    merges = [a for a in executed_actions if a["action_type"] in ("auto_merge", "merge")]
    splits = [a for a in executed_actions if a["action_type"] in ("auto_split", "split")]
    rejects = [a for a in executed_actions if a["action_type"] == "reject"]
    print(f"  Executed merges: {len(merges)}, splits: {len(splits)}, rejects: {len(rejects)}")

    entities = read_jsonl(CANONICAL_PATH)
    entities_by_id = {e["canonical_id"]: e for e in entities}
    links = read_jsonl(CANONICAL_LINKS_PATH)
    print(f"  Loaded {len(entities)} entities, {len(links)} links")

    max_id = 0
    for e in entities:
        parts = e["canonical_id"].split("_")
        if len(parts) >= 3:
            try: max_id = max(max_id, int(parts[-1]))
            except ValueError: pass
    print(f"  Max existing ID: {max_id}")

    updated_entities: Dict[str, Dict] = {}
    deprecated = set()
    new_entities: List[Dict] = []

    # Load merge_map from audit
    merge_map_path = AUDIT_DIR / "merge_map.jsonl"
    merge_map: Dict[str, str] = {}
    audit_split_map: Dict[str, List[str]] = {}
    if merge_map_path.exists():
        with open(merge_map_path, encoding="utf-8") as f:
            for line in f:
                if not line.strip(): continue
                r = json.loads(line)
                if "from_canonical_id" in r:
                    merge_map[r["from_canonical_id"]] = r["to_canonical_id"]
                elif "original_canonical_id" in r:
                    oid = r["original_canonical_id"]
                    if oid not in audit_split_map: audit_split_map[oid] = []
                    audit_split_map[oid].extend(r["new_canonical_ids"])
    print(f"  Merge map: {len(merge_map)} entries, split map: {len(audit_split_map)} originals")

    validate_merge_map(merge_map, entities, set(audit_split_map) | retirement_index(entities))

    # Process MERGES
    print(f"\n  Processing merges...")
    for eid, target_id in merge_map.items():
        if eid == target_id: continue
        deprecated.add(eid)
        if target_id not in entities_by_id: continue
        src = entities_by_id.get(eid); tgt = entities_by_id[target_id]
        if tgt.get("alias_list") is None: tgt["alias_list"] = []
        alias_entry = src["primary_name"] if src else eid
        if alias_entry not in tgt["alias_list"]: tgt["alias_list"].append(alias_entry)
        if src:
            tgt["source_evidence_count"] = tgt.get("source_evidence_count", 0) + src.get("source_evidence_count", 0)
            tgt["source_count"] = tgt.get("source_count", 0) + src.get("source_count", 0)
        tgt["updated_at"] = datetime.now(timezone.utc).isoformat()
        tgt["validation_status"] = "disambiguated"
        updated_entities[target_id] = tgt
    for eid in deprecated:
        if eid in entities_by_id:
            e = entities_by_id[eid]
            e["deprecated"] = True; e["merged_into"] = merge_map.get(eid)
            e["updated_at"] = datetime.now(timezone.utc).isoformat()
            updated_entities[eid] = e
    print(f"    Deprecated by merge: {len(deprecated)}")

    # Process SPLITS (handles per-cluster records from Phase 2)
    print(f"\n  Processing splits...")
    split_groups = defaultdict(list)
    for action in splits:
        oid = action["entity_ids"][0]
        split_groups[oid].append(action)

    split_originals = set()
    split_map: Dict[str, List[str]] = {}
    split_assignments: Dict[str, Dict[str, str]] = {}

    for oid, cluster_records in split_groups.items():
        if oid not in entities_by_id: continue
        split_originals.add(oid)
        original_entity = entities_by_id[oid]
        prefix = PREFIX_MAP.get(original_entity["entity_type"], original_entity["entity_type"][:2])
        group_name = cluster_records[0].get("evidence", {}).get("group_name", "?")
        print(f"    {oid} ({group_name}): {len(cluster_records)} clusters")
        new_ids = []
        for rec in sorted(cluster_records, key=lambda r: r.get("evidence", {}).get("cluster_id", 0)):
            ev = rec.get("evidence", {})
            cluster_id = ev.get("cluster_id", 0)
            cluster_source_ids = ev.get("cluster_source_ids", [])
            max_id += 1
            new_id = f"{prefix}_MAZU_{max_id:04d}"
            cluster_mentions = [m for m in links
                                if m.get("canonical_id") == oid and m.get("source_id") in set(cluster_source_ids)]
            for mention in cluster_mentions:
                mention_id = mention["mention_id"]
                if mention_id in split_assignments:
                    raise UnresolvedSplitReference(f"Mention belongs to multiple split clusters: {mention_id}")
                split_assignments[mention_id] = {"decision": "existing", "target_canonical_id": new_id}
            new_entity = deepcopy(original_entity)
            new_entity["canonical_id"] = new_id
            new_entity["primary_name"] = original_entity["primary_name"]
            new_entity["alias_list"] = None
            new_entity["source_evidence_count"] = len(cluster_mentions)
            new_entity["source_count"] = len(set(m["source_id"] for m in cluster_mentions))
            new_entity["created_at"] = datetime.now(timezone.utc).isoformat()
            new_entity["updated_at"] = datetime.now(timezone.utc).isoformat()
            new_entity["creator_id"] = "disambiguation_split"
            new_entity["validation_status"] = "disambiguated"
            new_entity["note"] = f"Split from {oid}: {rec.get('reasoning','')[:100]}"
            new_entity["x_split_from"] = oid
            new_entity["x_cluster_source_ids"] = list(cluster_source_ids)
            new_entities.append(new_entity); new_ids.append(new_id)
            print(f"      cluster {cluster_id}: {new_id} ({len(cluster_source_ids)} sources, {len(cluster_mentions)} mentions)")
        if new_ids: split_map[oid] = new_ids

    for oid in split_originals:
        if oid in entities_by_id:
            e = entities_by_id[oid]
            e["deprecated"] = True; e["split_into"] = split_map.get(oid, [])
            e["x_split_reason"] = "same_name_different_entity"
            e["updated_at"] = datetime.now(timezone.utc).isoformat()
            updated_entities[oid] = e

    print(f"    Split originals: {len(split_originals)}, new entities from splits: {len(new_entities)}")

    split_parents = set(split_map) | saved_split_parents()
    preview_entities = [updated_entities.get(e["canonical_id"], e) for e in entities] + new_entities
    preview_by_id = {e["canonical_id"]: e for e in preview_entities}
    preview_links = [
        resolve_mention(link, merge_map, split_parents, preview_by_id, split_assignments)
        for link in links
    ]
    validate_active_export(preview_entities, preview_links, split_parents)

    # Write canonical entities
    print(f"\n  Writing canonical entities...")
    out_entities = []
    for e in entities:
        if e["canonical_id"] in updated_entities: out_entities.append(updated_entities[e["canonical_id"]])
        else: out_entities.append(e)
    out_entities.extend(new_entities)
    release_path = RELEASE_DIR / "canonical_entities.jsonl"
    write_jsonl(release_path, out_entities)
    print(f"    {release_path} ({len(out_entities)} total, {len(new_entities)} new from splits, {len(deprecated)} deprecated)")

    # Redirect canonical links
    print(f"\n  Redirecting canonical links...")
    updated_links = 0
    for original, resolved in zip(links, preview_links):
        if original["canonical_id"] != resolved["canonical_id"]:
            resolved["updated_at"] = datetime.now(timezone.utc).isoformat()
            updated_links += 1
    links = preview_links
    links_path = RELEASE_DIR / "canonical_links.jsonl"
    write_jsonl(links_path, links)
    print(f"    {links_path} ({updated_links} links redirected)")

    write_json(RELEASE_DIR / "merge_map.json", merge_map)
    write_json(RELEASE_DIR / "split_map.json", split_map)
    print(f"    Maps: merge_map.json + split_map.json")

    # ── Phase 6: Final Report ──
    print(f"\n{'='*60}\n  PHASE 6: FINAL REPORT\n{'='*60}")

    by_action = defaultdict(int); by_phase = defaultdict(int)
    by_entity = defaultdict(int); by_status = defaultdict(int)
    total_actions = 0
    with open(audit_path, encoding="utf-8") as f:
        for line in f:
            if not line.strip(): continue
            rec = json.loads(line); total_actions += 1
            by_action[rec.get("action_type", "?")] += 1
            by_phase[rec.get("phase", "?")] += 1
            by_entity[rec.get("entity_type", "?")] += 1
            by_status[rec.get("status", "?")] += 1

    summary = {
        "total_actions": total_actions,
        "by_action_type": dict(by_action), "by_phase": dict(by_phase),
        "by_entity_type": dict(by_entity), "by_status": dict(by_status),
        "merge_map_entries": len(merge_map), "split_entities": len(split_map),
        "new_split_entities": len(new_entities), "deprecated_entities": len(deprecated),
        "final_entity_count": len(out_entities), "final_link_count": len(links),
    }
    print(f"  Total audit actions: {total_actions}")
    print(f"  By action: {dict(by_action)}")
    print(f"  By phase: {dict(by_phase)}")
    print(f"  By entity type: {dict(by_entity)}")
    print(f"  By status: {dict(by_status)}")
    print(f"  Merge map entries: {len(merge_map)}")
    print(f"  Split entities: {len(split_map)}")
    print(f"  New entities from splits: {len(new_entities)}")
    print(f"  Deprecated entities: {len(deprecated)}")
    print(f"  Final entity count: {len(out_entities)}")
    print(f"  Links redirected: {updated_links}")

    write_json(OUTPUT_DIR / "disambiguation_summary.json", summary)
    print(f"  Summary: {OUTPUT_DIR / 'disambiguation_summary.json'}")
    print(f"\n{'='*60}\n  PIPELINE COMPLETE\n{'='*60}")


# ═══════════════════════════════════════════════════════════════════════════════
#  Main
# ═══════════════════════════════════════════════════════════════════════════════
def main():
    parser = argparse.ArgumentParser(description="Entity Disambiguation Pipeline")
    parser.add_argument("--phase", type=str, default="1,2,3,4,5,6",
                        help="Phases: 1=RuleEngine 2=SameName 3=DiffName 4=HumanQueue 5=Apply 6=Report")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    phases = [int(p.strip()) for p in args.phase.split(",")]

    audit = AuditTrail(AUDIT_DIR)
    ctx = ContextBuilder()
    api_key = None

    print("Loading data...")
    entities = read_jsonl(CANONICAL_PATH)
    print(f"  Canonical entities: {len(entities)}")
    source_files = sorted(ALIGNED_DIR.glob("MAZU_DA_*.json"))
    print(f"  Source files: {len(source_files)}")
    ctx.build(source_files, entities)
    print(f"  Mention index: {len(ctx.mention_index)} entities, {len(ctx.source_meta)} docs")

    if args.dry_run:
        _dry_run(entities, ctx)
        return

    api_key = load_api_key()
    if not api_key:
        print("[ERROR] No DeepSeek API key."); sys.exit(1)
    print(f"API Key: {api_key[:8]}...{api_key[-4:]}, Model: {CONFIG['model']}")

    merge_map: Dict[str, str] = {}

    # ── Phase 1: Rule Engine ──
    if 1 in phases:
        engine = RuleEngine(audit, ctx)
        merge_map.update(engine.run(entities))
    else:
        merge_map = audit.load_merge_map()
        print(f"  Loaded existing merge_map: {len(merge_map)} entries")

    # ── Phase 2: Same-name Verification (Temple + Person LLM pairwise) ──
    if 2 in phases:
        print(f"\n{'='*60}\n  Phase 2a: Temple Disambiguation (location-aware pairwise)\n{'='*60}")
        temple_dis = TempleDisambiguator(
            ctx, audit, api_key,
            model=CONFIG["model"], base_url=CONFIG["base_url"],
            temperature=CONFIG["temperature"], max_tokens=CONFIG["max_output_tokens"],
            timeout=CONFIG["timeout"], max_retries=CONFIG["max_retries"],
            retry_sleep=CONFIG["retry_sleep"],
            auto_confidence=CONFIG["auto_confidence"],
            llm_confidence_min=CONFIG["llm_confidence_min"],
            delay_between=CONFIG.get("delay_between_batches", 1.0))
        temple_stats = temple_dis.run(entities, merge_map)
        print(f"  Temple done: {temple_stats}")

        print(f"\n{'='*60}\n  Phase 2b: Person Disambiguation (identity-aware pairwise)\n{'='*60}")
        person_dis = PersonDisambiguator(
            ctx, audit, api_key,
            model=CONFIG["model"], base_url=CONFIG["base_url"],
            temperature=CONFIG["temperature"], max_tokens=CONFIG["max_output_tokens"],
            timeout=CONFIG["timeout"], max_retries=CONFIG["max_retries"],
            retry_sleep=CONFIG["retry_sleep"],
            auto_confidence=CONFIG["auto_confidence"],
            llm_confidence_min=CONFIG["llm_confidence_min"],
            delay_between=CONFIG.get("delay_between_batches", 1.0))
        person_stats = person_dis.run(entities, merge_map)
        print(f"  Person done: {person_stats}")

    # ── Phase 3: Diff-name Matching ──
    if 3 in phases:
        run_phase3_diff_name(ctx, audit, api_key, merge_map)

    # ── Phase 4-6: Human Review + Apply + Report ──
    if any(p in phases for p in [4, 5, 6]):
        run_phase456(audit)

    print(f"\nPipeline complete.")


def _dry_run(entities: List[Dict], ctx: ContextBuilder):
    """Print summary without making API calls."""
    print(f"\n{'='*60}\n  DRY-RUN: Disambiguation Pipeline Summary\n{'='*60}")

    re_dry = RuleEngine.__new__(RuleEngine)
    nname_groups = defaultdict(list)
    for e in entities:
        nname = re_dry._normalize_name(e["primary_name"])
        nname_groups[(e["entity_type"], nname)].append(e)
    rule_candidates = sum(1 for g in nname_groups.values()
                          if len(g) >= 2 and len({e["primary_name"] for e in g}) >= 2)
    print(f"\nPhase 1 - Rule Engine: {rule_candidates} groups to auto-merge")

    target_types = CONFIG["same_name_types"]
    same_name = [e for e in entities
                 if e["entity_type"] in target_types
                 and e["source_count"] >= CONFIG["same_name_min_docs"]]
    print(f"\nPhase 2 - Same-name Verification ({', '.join(target_types)}): {len(same_name)} candidates")
    for t in target_types:
        print(f"    {t}: {sum(1 for e in same_name if e['entity_type'] == t)}")

    pairs = read_jsonl(CANDIDATES_PATH) if CANDIDATES_PATH.exists() else []
    target_types_dn = CONFIG["diff_name_types"]
    dn_pairs = [p for p in pairs if p["entity_type"] in target_types_dn]
    auto = [p for p in dn_pairs if p.get("confidence", 0) >= CONFIG["auto_confidence"]]
    llm = [p for p in dn_pairs if CONFIG["llm_confidence_min"] <= p.get("confidence", 0) < CONFIG["auto_confidence"]]
    human = [p for p in dn_pairs if p.get("confidence", 0) < CONFIG["llm_confidence_min"]]
    print(f"\nPhase 3 - Diff-name Matching ({', '.join(target_types_dn)}):")
    print(f"  Auto: {len(auto)}, LLM: {len(llm)}, Human: {len(human)}, Total: {len(dn_pairs)}")

    total_calls = min(len(same_name), 84) + (len(llm) // CONFIG["diff_name_batch_size"] + 1)
    print(f"\nEstimated LLM calls: ~{total_calls}")


if __name__ == "__main__":
    main()
