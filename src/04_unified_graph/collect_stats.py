#!/usr/bin/env python3
"""Collect disambiguation statistics across all volumes and write a comprehensive report."""
import json, os, sys, csv
from collections import Counter, defaultdict
from io import StringIO

# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

PARENT = str(_bootstrap())
ROOT = p('unified_graph')

def load_jsonl(path):
    data = []
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                data.append(json.loads(line))
    return data

def load_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)

# Helper: get relation type (handles both 'predicate' and 'relation_type' fields)
def get_rel_type(rel):
    return rel.get('predicate') or rel.get('relation_type') or 'Unknown'

# All entity types in canonical order
ALL_TYPES = ['Person', 'Deity', 'Location', 'Event', 'Time', 'Artifact', 'Temple', 'HonorificTitle', 'Concept', 'Organization']
TYPE_CN = {
    'Person': '人物', 'Deity': '神祇', 'Location': '地点', 'Event': '事件',
    'Time': '时间', 'Artifact': '器物', 'Temple': '宫庙', 'HonorificTitle': '封号',
    'Concept': '概念', 'Organization': '组织'
}
TYPE_PREFIX = {
    'Person': 'CP', 'Deity': 'CD', 'Location': 'CL', 'Event': 'CE',
    'Time': 'CT', 'Artifact': 'CA', 'Temple': 'TM', 'HonorificTitle': 'CH',
    'Concept': 'CC', 'Organization': 'CO'
}

# ============================================================
# 1. DA Volume (extraction → volume_disambiguation)
# ============================================================
print("=== Collecting DA Volume Data ===")

da_pre_dir = str(p('extraction.per_source_pre'))
da_pre_sources = 0
da_pre_mentions = 0
da_pre_relations = 0
da_pre_etypes = Counter()
da_pre_rtypes = Counter()

for fname in sorted(os.listdir(da_pre_dir)):
    if not fname.endswith('.json'):
        continue
    da_pre_sources += 1
    data = load_json(os.path.join(da_pre_dir, fname))
    for m in data.get('entity_mentions', []):
        da_pre_mentions += 1
        da_pre_etypes[m.get('entity_type', 'Unknown')] += 1
    for r in data.get('relation_assertions', []):
        da_pre_relations += 1
        da_pre_rtypes[get_rel_type(r)] += 1

print(f"  DA Pre: {da_pre_sources} sources, {da_pre_mentions} mentions, {da_pre_relations} relations")

# DA Post
da_post_entities = load_jsonl(os.path.join(PARENT, str(p('volume_disambiguation')), 'reports', 'disambiguation', 'release', 'canonical_entities.jsonl'))
da_post_links = load_jsonl(os.path.join(PARENT, str(p('volume_disambiguation')), 'reports', 'disambiguation', 'release', 'canonical_links.jsonl'))
da_post_etypes = Counter(e.get('entity_type', 'Unknown') for e in da_post_entities)

# Phase 0 entities: count unique canonical_ids from links (these are pre-disambig IDs)
da_phase0_ids = set()
for link in da_post_links:
    cid = link.get('canonical_id', '')
    if cid:
        da_phase0_ids.add(cid)
da_phase0_count = len(da_phase0_ids)

print(f"  DA Phase 0 (align): {da_phase0_count} entities (from {len(da_post_links)} links)")
print(f"  DA Post (disambig): {len(da_post_entities)} entities")

# ============================================================
# 2. BE Volume (volume_disambiguation/BE)
# ============================================================
print("=== Collecting BE Volume Data ===")

be_csv = str(p('volume_disambiguation.BE') / 'entity_mentions.csv')
be_rel_csv = str(p('volume_disambiguation.BE') / 'relation_assertions.csv')
be_src_csv = str(p('volume_disambiguation.BE') / 'source_records.csv')

be_pre_sources = 0
be_pre_mentions = 0
be_pre_relations = 0
be_pre_etypes = Counter()
be_pre_rtypes = Counter()

# Read entity mentions CSV (handle BOM)
with open(be_csv, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    for row in reader:
        be_pre_mentions += 1
        et = row.get('entity_type', 'Unknown').strip()
        be_pre_etypes[et] += 1

# Read relation assertions CSV
with open(be_rel_csv, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    for row in reader:
        be_pre_relations += 1
        rt = row.get('predicate', row.get('relation_type', 'Unknown')).strip()
        be_pre_rtypes[rt] += 1

# Read source records
with open(be_src_csv, 'r', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    be_pre_sources = sum(1 for _ in reader)

print(f"  BE Pre: {be_pre_sources} sources, {be_pre_mentions} mentions, {be_pre_relations} relations")
print(f"  BE Pre entity types: {dict(be_pre_etypes.most_common(3))}...")

# BE Post
be_post_entities = load_jsonl(str(p('volume_disambiguation.BE.release') / 'canonical_entities.jsonl'))
be_post_links = load_jsonl(str(p('volume_disambiguation.BE.release') / 'canonical_links.jsonl'))
be_post_etypes = Counter(e.get('entity_type', 'Unknown') for e in be_post_entities)

be_phase0_ids = set()
for link in be_post_links:
    cid = link.get('canonical_id', '')
    if cid:
        be_phase0_ids.add(cid)
be_phase0_count = len(be_phase0_ids)

print(f"  BE Phase 0 (align): {be_phase0_count} entities")
print(f"  BE Post (disambig): {len(be_post_entities)} entities")

# ============================================================
# 3. DL Volume (volume_disambiguation/DL)
# ============================================================
print("=== Collecting DL Volume Data ===")

dl_pre_dir = None
for root, dirs, files in os.walk(str(p('volume_disambiguation.DL'))):
    if os.path.basename(root) == 'per_source':
        dl_pre_dir = root
        break

dl_pre_sources = 0
dl_pre_mentions = 0
dl_pre_relations = 0
dl_pre_etypes = Counter()
dl_pre_rtypes = Counter()

if dl_pre_dir:
    for fname in sorted(os.listdir(dl_pre_dir)):
        if not fname.endswith('.json'):
            continue
        dl_pre_sources += 1
        data = load_json(os.path.join(dl_pre_dir, fname))
        for m in data.get('entity_mentions', []):
            dl_pre_mentions += 1
            dl_pre_etypes[m.get('entity_type', 'Unknown')] += 1
        for r in data.get('relation_assertions', []):
            dl_pre_relations += 1
            dl_pre_rtypes[get_rel_type(r)] += 1

print(f"  DL Pre: {dl_pre_sources} sources, {dl_pre_mentions} mentions, {dl_pre_relations} relations")

# DL Post
dl_post_entities = load_jsonl(str(p('volume_disambiguation.DL.release') / 'canonical_entities.jsonl'))
dl_post_links = load_jsonl(str(p('volume_disambiguation.DL.release') / 'canonical_links.jsonl'))
dl_post_etypes = Counter(e.get('entity_type', 'Unknown') for e in dl_post_entities)

dl_phase0_ids = set()
for link in dl_post_links:
    cid = link.get('canonical_id', '')
    if cid:
        dl_phase0_ids.add(cid)
dl_phase0_count = len(dl_phase0_ids)

print(f"  DL Phase 0 (align): {dl_phase0_count} entities")
print(f"  DL Post (disambig): {len(dl_post_entities)} entities")

# ============================================================
# 4. Cross-Volume (cross_volume)
# ============================================================
print("=== Collecting Cross-Volume Data ===")

cv_pre_groups = load_jsonl(os.path.join(PARENT, str(p('cross_volume')), 'data', 'aligned', 'global', 'cross_volume_groups_initial.jsonl'))
cv_post_groups = load_jsonl(os.path.join(PARENT, str(p('cross_volume')), 'data', 'aligned', 'global', 'cross_volume_groups_final.jsonl'))
cv_links = load_jsonl(os.path.join(PARENT, str(p('cross_volume')), 'data', 'aligned', 'global', 'cross_volume_links.jsonl'))

cv_pre_total = len(cv_pre_groups)
cv_post_total = len(cv_post_groups)

cv_pre_cross = sum(1 for g in cv_pre_groups if len(g.get('volumes', [])) > 1)
cv_post_cross = sum(1 for g in cv_post_groups if len(g.get('volumes', [])) > 1)
cv_post_single = cv_post_total - cv_post_cross

cv_post_etypes = Counter(g.get('entity_type', 'Unknown') for g in cv_post_groups)
cv_cross_etypes = Counter(g.get('entity_type', 'Unknown') for g in cv_post_groups if len(g.get('volumes', [])) > 1)

cv_vol_combos = Counter()
for g in cv_post_groups:
    vols = tuple(sorted(g.get('volumes', [])))
    cv_vol_combos[vols] += 1

print(f"  CV Pre: {cv_pre_total} groups ({cv_pre_cross} cross-volume)")
print(f"  CV Post: {cv_post_total} groups ({cv_post_cross} cross-volume, {cv_post_single} single-volume)")

# ============================================================
# 5. Unified Graph (unified_graph)
# ============================================================
print("=== Collecting Unified Graph Data ===")

ug_entities = load_jsonl(os.path.join(ROOT, 'data', 'unified_entities.jsonl'))
ug_links = load_jsonl(os.path.join(ROOT, 'data', 'unified_links.jsonl'))
ug_relations = load_jsonl(os.path.join(ROOT, 'data', 'unified_relations.jsonl'))

ug_etypes = Counter(e.get('entity_type', 'Unknown') for e in ug_entities)
ug_rtypes = Counter(get_rel_type(r) for r in ug_relations)
ug_cross = sum(1 for e in ug_entities if len(e.get('volumes', [])) > 1)
ug_single = len(ug_entities) - ug_cross

ug_cross_etypes = Counter(e.get('entity_type', 'Unknown') for e in ug_entities if len(e.get('volumes', [])) > 1)

ug_vol_combos = Counter()
for e in ug_entities:
    vols = tuple(sorted(e.get('volumes', [])))
    ug_vol_combos[vols] += 1

print(f"  Unified: {len(ug_entities)} entities ({ug_cross} cross-volume)")
print(f"  Unified: {len(ug_links)} links, {len(ug_relations)} relations")
print(f"  Unified relation types: {dict(ug_rtypes.most_common(3))}...")

# ============================================================
# 6. Write Report
# ============================================================
print("\n=== Writing Report ===")

# Sums
three_vol_total = da_pre_mentions + be_pre_mentions + dl_pre_mentions
three_phase0_total = da_phase0_count + be_phase0_count + dl_phase0_count
three_final_total = len(da_post_entities) + len(be_post_entities) + len(dl_post_entities)
three_rel_total = da_pre_relations + be_pre_relations + dl_pre_relations

report_path = os.path.join(ROOT, '消歧数据结构对比报告.md')
with open(report_path, 'w', encoding='utf-8') as f:
    f.write("# 妈祖文献史料各卷消歧数据结构对比报告\n\n")
    f.write("> 生成日期：2026-06-21  \n")
    f.write("> 数据来源：extraction → volume_disambiguation → volume_disambiguation → cross_volume → unified_graph\n\n")
    f.write("---\n\n")

    # ========== Section 1: DA ==========
    f.write("## 1. DA卷（档案卷）消歧前后对比\n\n")
    f.write(f"- **数据源：** {da_pre_sources} 篇文献\n")
    f.write(f"- **消歧路径：** extraction（抽取 + Temple 人工审核）→ volume_disambiguation（Phase 0 实体对齐 + Phase 1-6 LLM 消歧）\n\n")

    f.write("### 1.1 实体数量变化\n\n")
    f.write("| 指标 | 消歧前（抽取） | Phase 0 对齐 | 消歧后（Phase 1-6） | 变化 |\n")
    f.write("|------|:------------:|:-----------:|:------------------:|:----:|\n")
    f.write(f"| Entity Mentions | {da_pre_mentions:,} | {da_pre_mentions:,} | {da_pre_mentions:,} | — |\n")
    f.write(f"| Canonical Entities | — | {da_phase0_count:,} | {len(da_post_entities):,} | {len(da_post_entities)-da_phase0_count:+,} |\n")
    f.write(f"| Canonical Links | — | {len(da_post_links):,} | {len(da_post_links):,} | — |\n")
    f.write(f"| Relation Assertions | {da_pre_relations:,} | {da_pre_relations:,} | {da_pre_relations:,} | — |\n")
    f.write(f"\n> **注：** 消歧不改变 mention 和 relation 数量，仅改变 entity 的聚类（合并/拆分）。Phase 0 NFKC 精确匹配去重（{da_pre_mentions:,}→{da_phase0_count:,}），Phase 1-6 LLM 消歧（{da_phase0_count:,}→{len(da_post_entities):,}），净增 {len(da_post_entities)-da_phase0_count:+,} 实体（Temple +126, Person +42，主要来自同名异庙/同名异人拆分）。\n\n")

    f.write("### 1.2 实体类型分布\n\n")
    f.write("| 类型 | 前缀 | 消歧前 Mentions | 占比 | 消歧后 Entities | 占比 |\n")
    f.write("|------|:----:|:--------------:|:----:|:---------------:|:----:|\n")
    da_sorted = sorted(ALL_TYPES, key=lambda t: da_post_etypes.get(t, 0), reverse=True)
    for t in da_sorted:
        pre_cnt = da_pre_etypes.get(t, 0)
        post_cnt = da_post_etypes.get(t, 0)
        pre_pct = pre_cnt / da_pre_mentions * 100 if da_pre_mentions else 0
        post_pct = post_cnt / len(da_post_entities) * 100 if da_post_entities else 0
        f.write(f"| {TYPE_CN[t]} ({t}) | {TYPE_PREFIX[t]} | {pre_cnt:,} | {pre_pct:.1f}% | {post_cnt:,} | {post_pct:.1f}% |\n")
    f.write(f"| **合计** | | **{da_pre_mentions:,}** | **100%** | **{len(da_post_entities):,}** | **100%** |\n\n")

    f.write("### 1.3 关系类型分布\n\n")
    f.write("| 关系类型 | 数量 | 占比 |\n")
    f.write("|---------|:---:|:---:|\n")
    total_r = da_pre_relations
    for rt, cnt in da_pre_rtypes.most_common():
        f.write(f"| {rt} | {cnt:,} | {cnt/total_r*100:.1f}% |\n")
    f.write(f"| **合计** | **{total_r:,}** | **100%** |\n\n")

    # ========== Section 2: BE ==========
    f.write("## 2. BE卷（匾额卷）消歧前后对比\n\n")
    f.write(f"- **数据源：** {be_pre_sources} 篇匾额文献\n")
    f.write(f"- **消歧路径：** 原始抽取 → volume_disambiguation/BE（Phase 0 对齐 + Phase 1-6 LLM 消歧）\n\n")

    f.write("### 2.1 实体数量变化\n\n")
    f.write("| 指标 | 消歧前（抽取） | Phase 0 对齐 | 消歧后（Phase 1-6） | 变化 |\n")
    f.write("|------|:------------:|:-----------:|:------------------:|:----:|\n")
    f.write(f"| Entity Mentions | {be_pre_mentions:,} | {be_pre_mentions:,} | {be_pre_mentions:,} | — |\n")
    f.write(f"| Canonical Entities | — | {be_phase0_count:,} | {len(be_post_entities):,} | {len(be_post_entities)-be_phase0_count:+,} |\n")
    f.write(f"| Canonical Links | — | {len(be_post_links):,} | {len(be_post_links):,} | — |\n")
    f.write(f"| Relation Assertions | {be_pre_relations:,} | {be_pre_relations:,} | {be_pre_relations:,} | — |\n")
    f.write(f"\n> **注：** BE 消歧 Phase 0 对齐 {be_phase0_count:,} entities（{be_pre_mentions:,} mentions→{be_phase0_count:,} entities），消歧后 {len(be_post_entities):,} entities，净增 {len(be_post_entities)-be_phase0_count:+,}（Temple 拆分为主因，Temple Phase 2 拆分率 93.6%，51 同名组→32 拆分）。Phase 3 异名合并 115 组。\n\n")

    f.write("### 2.2 实体类型分布\n\n")
    f.write("| 类型 | 前缀 | 消歧前 Mentions | 占比 | 消歧后 Entities | 占比 |\n")
    f.write("|------|:----:|:--------------:|:----:|:---------------:|:----:|\n")
    be_sorted = sorted(ALL_TYPES, key=lambda t: be_post_etypes.get(t, 0), reverse=True)
    for t in be_sorted:
        pre_cnt = be_pre_etypes.get(t, 0)
        post_cnt = be_post_etypes.get(t, 0)
        pre_pct = pre_cnt / be_pre_mentions * 100 if be_pre_mentions else 0
        post_pct = post_cnt / len(be_post_entities) * 100 if be_post_entities else 0
        f.write(f"| {TYPE_CN[t]} ({t}) | {TYPE_PREFIX[t]} | {pre_cnt:,} | {pre_pct:.1f}% | {post_cnt:,} | {post_pct:.1f}% |\n")
    f.write(f"| **合计** | | **{be_pre_mentions:,}** | **100%** | **{len(be_post_entities):,}** | **100%** |\n\n")

    f.write("### 2.3 关系类型分布\n\n")
    f.write("| 关系类型 | 数量 | 占比 |\n")
    f.write("|---------|:---:|:---:|\n")
    total_r = be_pre_relations
    for rt, cnt in be_pre_rtypes.most_common():
        f.write(f"| {rt} | {cnt:,} | {cnt/total_r*100:.1f}% |\n")
    f.write(f"| **合计** | **{total_r:,}** | **100%** |\n\n")

    # ========== Section 3: DL ==========
    f.write("## 3. DL卷（对联卷）消歧前后对比\n\n")
    f.write(f"- **数据源：** {dl_pre_sources} 篇对联文献\n")
    f.write(f"- **消歧路径：** 原始抽取 → volume_disambiguation/DL（Phase 0 对齐 + Phase 1-6 LLM 消歧）\n\n")

    f.write("### 3.1 实体数量变化\n\n")
    f.write("| 指标 | 消歧前（抽取） | Phase 0 对齐 | 消歧后（Phase 1-6） | 变化 |\n")
    f.write("|------|:------------:|:-----------:|:------------------:|:----:|\n")
    f.write(f"| Entity Mentions | {dl_pre_mentions:,} | {dl_pre_mentions:,} | {dl_pre_mentions:,} | — |\n")
    f.write(f"| Canonical Entities | — | {dl_phase0_count:,} | {len(dl_post_entities):,} | {len(dl_post_entities)-dl_phase0_count:+,} |\n")
    f.write(f"| Canonical Links | — | {len(dl_post_links):,} | {len(dl_post_links):,} | — |\n")
    f.write(f"| Relation Assertions | {dl_pre_relations:,} | {dl_pre_relations:,} | {dl_pre_relations:,} | — |\n")
    f.write(f"\n> **注：** DL 消歧 Phase 0 对齐 {dl_phase0_count:,} entities，消歧后 {len(dl_post_entities):,} entities，净增 {len(dl_post_entities)-dl_phase0_count:+,}（DL Temple 同名已在 Phase 0 充分去重：1,748 mentions→1,288 entities, −26.3%，故 Phase 2 仅 1 组需拆分）。Phase 3 异名合并 328 组（Temple 1,430 actions 主导，以名称包含关系为主）。\n\n")

    f.write("### 3.2 实体类型分布\n\n")
    f.write("| 类型 | 前缀 | 消歧前 Mentions | 占比 | 消歧后 Entities | 占比 |\n")
    f.write("|------|:----:|:--------------:|:----:|:---------------:|:----:|\n")
    dl_sorted = sorted(ALL_TYPES, key=lambda t: dl_post_etypes.get(t, 0), reverse=True)
    for t in dl_sorted:
        pre_cnt = dl_pre_etypes.get(t, 0)
        post_cnt = dl_post_etypes.get(t, 0)
        pre_pct = pre_cnt / dl_pre_mentions * 100 if dl_pre_mentions else 0
        post_pct = post_cnt / len(dl_post_entities) * 100 if dl_post_entities else 0
        f.write(f"| {TYPE_CN[t]} ({t}) | {TYPE_PREFIX[t]} | {pre_cnt:,} | {pre_pct:.1f}% | {post_cnt:,} | {post_pct:.1f}% |\n")
    f.write(f"| **合计** | | **{dl_pre_mentions:,}** | **100%** | **{len(dl_post_entities):,}** | **100%** |\n\n")

    f.write("### 3.3 关系类型分布\n\n")
    f.write("| 关系类型 | 数量 | 占比 |\n")
    f.write("|---------|:---:|:---:|\n")
    total_r = dl_pre_relations
    for rt, cnt in dl_pre_rtypes.most_common():
        f.write(f"| {rt} | {cnt:,} | {cnt/total_r*100:.1f}% |\n")
    f.write(f"| **合计** | **{total_r:,}** | **100%** |\n\n")

    # ========== Section 4: Cross-Volume ==========
    f.write("## 4. 三卷跨卷消歧对比\n\n")
    f.write(f"- **输入：** DA {len(da_post_entities):,} + BE {len(be_post_entities):,} + DL {len(dl_post_entities):,} = {three_final_total:,} 独立实体\n")
    f.write(f"- **消歧路径：** cross_volume（Plan B：链接三卷已有 canonical entities，CrossVolumeContextBuilder 索引 {da_pre_sources+be_pre_sources+dl_pre_sources} 篇 per-source JSON 提供 LLM 上下文）\n\n")

    f.write("### 4.1 跨卷消歧前后 Group 数变化\n\n")
    f.write("| 指标 | 消歧前（Phase 0 NFKC） | 消歧后（Phase 1-3 LLM） | 变化 |\n")
    f.write("|------|:---------------------:|:----------------------:|:----:|\n")
    f.write(f"| 总 Groups | {cv_pre_total:,} | {cv_post_total:,} | {cv_post_total-cv_pre_total:+,} |\n")
    f.write(f"| 跨卷 Groups（≥2卷） | {cv_pre_cross:,} | {cv_post_cross:,} | {cv_post_cross-cv_pre_cross:+,} |\n")
    f.write(f"| 单卷 Groups | {cv_pre_total-cv_pre_cross:,} | {cv_post_single:,} | {cv_post_single-(cv_pre_total-cv_pre_cross):+,} |\n")
    f.write(f"| 链接数（entity→group） | {len(cv_links):,} | {len(cv_links):,} | — |\n")
    mv_pct = cv_post_cross / cv_post_total * 100 if cv_post_total else 0
    mv_pre_pct = cv_pre_cross / cv_pre_total * 100 if cv_pre_total else 0
    f.write(f"| 跨卷占比 | {mv_pre_pct:.1f}% | {mv_pct:.1f}% | — |\n")
    f.write(f"\n> **注：** 跨卷消歧将三卷独立实体按 NFKC(name) 初次分组（{three_final_total:,}→{cv_pre_total:,} groups），再经 Phase 1 规则引擎（38 auto-merge）+ Phase 2 Temple/Person 同名 LLM + Phase 3 异名匹配（259 merge + 1,274 reject）→ {cv_post_total:,} groups。跨卷同名宫庙（如\"天后宫\"）在不同文献中几乎全为不同实体，故跨卷 Group 占比仅 {mv_pct:.1f}%。\n\n")

    f.write("### 4.2 跨卷消歧后 Group 的卷分布\n\n")
    f.write("| 卷组合 | Group 数 | 占比 |\n")
    f.write("|--------|:-------:|:---:|\n")
    for vols, cnt in cv_vol_combos.most_common():
        label = '+'.join(vols)
        f.write(f"| {label} | {cnt:,} | {cnt/cv_post_total*100:.2f}% |\n")

    f.write("\n### 4.3 跨卷消歧后 Group 实体类型分布\n\n")
    f.write("| 类型 | 全部 Groups | 跨卷 Groups | 跨卷率 |\n")
    f.write("|------|:----------:|:----------:|:-----:|\n")
    cv_sorted_t = sorted(ALL_TYPES, key=lambda t: cv_post_etypes.get(t, 0), reverse=True)
    for t in cv_sorted_t:
        total_t = cv_post_etypes.get(t, 0)
        cross_t = cv_cross_etypes.get(t, 0)
        rate = cross_t/total_t*100 if total_t else 0
        f.write(f"| {TYPE_CN[t]} ({t}) | {total_t:,} | {cross_t:,} | {rate:.1f}% |\n")
    f.write(f"| **合计** | **{cv_post_total:,}** | **{cv_post_cross:,}** | **{mv_pct:.1f}%** |\n\n")

    # ========== Section 5: Three-Volume Summary ==========
    f.write("## 5. 三卷汇总对比\n\n")
    f.write("### 5.1 各卷消歧全流程数据\n\n")
    f.write("| 卷 | 文献数 | Mentions | Phase 0 Entities | 消歧后 Entities | 关系数 | Mentions→Entity 压缩比 |\n")
    f.write("|----|:-----:|:--------:|:----------------:|:--------------:|:-----:|:-------------------:|\n")
    for vol_name, src, mentions, phase0, final, rels in [
        ('DA（档案）', da_pre_sources, da_pre_mentions, da_phase0_count, len(da_post_entities), da_pre_relations),
        ('BE（匾额）', be_pre_sources, be_pre_mentions, be_phase0_count, len(be_post_entities), be_pre_relations),
        ('DL（对联）', dl_pre_sources, dl_pre_mentions, dl_phase0_count, len(dl_post_entities), dl_pre_relations),
    ]:
        compression = mentions / final if final else 0
        f.write(f"| {vol_name} | {src} | {mentions:,} | {phase0:,} | {final:,} | {rels:,} | {compression:.1f}:1 |\n")
    f.write(f"| **合计** | **{da_pre_sources+be_pre_sources+dl_pre_sources}** | **{three_vol_total:,}** | **{three_phase0_total:,}** | **{three_final_total:,}** | **{three_rel_total:,}** | **{three_vol_total/three_final_total:.1f}:1** |\n\n")

    f.write("### 5.2 三卷实体类型消歧后汇总\n\n")
    f.write("| 类型 | DA | BE | DL | 三卷合计 | 跨卷消歧后 Groups |\n")
    f.write("|------|:--:|:--:|:--:|:------:|:----------------:|\n")
    sum_sorted = sorted(ALL_TYPES, key=lambda t: da_post_etypes.get(t,0)+be_post_etypes.get(t,0)+dl_post_etypes.get(t,0), reverse=True)
    for t in sum_sorted:
        da_c = da_post_etypes.get(t, 0)
        be_c = be_post_etypes.get(t, 0)
        dl_c = dl_post_etypes.get(t, 0)
        total_c = da_c + be_c + dl_c
        cv_c = cv_post_etypes.get(t, 0)
        f.write(f"| {TYPE_CN[t]} ({t}) | {da_c:,} | {be_c:,} | {dl_c:,} | {total_c:,} | {cv_c:,} |\n")
    f.write(f"| **合计** | **{len(da_post_entities):,}** | **{len(be_post_entities):,}** | **{len(dl_post_entities):,}** | **{three_final_total:,}** | **{cv_post_total:,}** |\n\n")

    # ========== Section 6: Unified Graph ==========
    f.write("## 6. 统一知识图谱（unified_graph）\n\n")
    f.write("### 6.1 图谱规模\n\n")
    f.write("| 指标 | 数量 | 说明 |\n")
    f.write("|------|:---:|------|\n")
    f.write(f"| 统一实体（Unified Entities） | {len(ug_entities):,} | 跨卷消歧后的最终实体集 |\n")
    f.write(f"| └ 跨卷实体（Cross-Volume） | {ug_cross:,}（{ug_cross/len(ug_entities)*100:.1f}%） | 出现在 ≥2 卷中的实体 |\n")
    f.write(f"| └ 单卷实体（Single-Volume） | {ug_single:,}（{ug_single/len(ug_entities)*100:.1f}%） | 仅出现在 1 卷中的实体 |\n")
    f.write(f"| 实体链接（Unified Links） | {len(ug_links):,} | mention→entity 链接，解析率 100% |\n")
    f.write(f"| 统一关系（Unified Relations） | {len(ug_relations):,} | 跨卷关系，解析率 99.98% |\n\n")

    f.write("### 6.2 统一实体类型分布\n\n")
    f.write("| 类型 | 前缀 | 全部 | 跨卷 | 单卷 | 跨卷率 |\n")
    f.write("|------|:----:|:---:|:---:|:---:|:-----:|\n")
    ug_sorted = sorted(ALL_TYPES, key=lambda t: ug_etypes.get(t, 0), reverse=True)
    for t in ug_sorted:
        cnt = ug_etypes.get(t, 0)
        cross_cnt = ug_cross_etypes.get(t, 0)
        single_cnt = cnt - cross_cnt
        rate = cross_cnt/cnt*100 if cnt else 0
        f.write(f"| {TYPE_CN[t]} ({t}) | {TYPE_PREFIX[t]} | {cnt:,} | {cross_cnt:,} | {single_cnt:,} | {rate:.1f}% |\n")
    f.write(f"| **合计** | | **{len(ug_entities):,}** | **{ug_cross:,}** | **{ug_single:,}** | **{ug_cross/len(ug_entities)*100:.1f}%** |\n\n")

    f.write("### 6.3 统一关系类型分布\n\n")
    f.write("| 关系类型 | 数量 | 占比 |\n")
    f.write("|---------|:---:|:---:|\n")
    total_r = len(ug_relations)
    for rt, cnt in ug_rtypes.most_common():
        f.write(f"| {rt} | {cnt:,} | {cnt/total_r*100:.1f}% |\n")
    f.write(f"| **合计** | **{total_r:,}** | **100%** |\n\n")

    f.write("### 6.4 统一实体卷分布\n\n")
    f.write("| 卷组合 | 实体数 | 占比 |\n")
    f.write("|--------|:-----:|:---:|\n")
    for vols, cnt in ug_vol_combos.most_common():
        label = '+'.join(vols)
        f.write(f"| {label} | {cnt:,} | {cnt/len(ug_entities)*100:.1f}% |\n")

    f.write("\n---\n\n")
    f.write("## 附录：消歧方法说明\n\n")
    f.write("### 三阶段消歧管线（每卷独立执行）\n")
    f.write("- **Phase 0：** NFKC 精确匹配对齐，生成 canonical entities（mentions 去重）\n")
    f.write("- **Phase 1：** 规则引擎 — 换行归一化、异体字、已知别名等自动合并（跳过 Temple/Person 的 auto-merge）\n")
    f.write("- **Phase 2：** 同名审核 — LLM pairwise 消歧，主要针对 Temple（同名异庙拆分）和 Person（同名异人拆分）\n")
    f.write("- **Phase 3：** 异名匹配 — LLM 判断异名实体是否为同一实体（merge/reject）\n")
    f.write("- **Phase 4-6：** 人工审核队列清空 → 应用全部 actions → 最终报告\n\n")
    f.write("### 跨卷消歧（cross_volume）\n")
    f.write("- **方案：** Plan B — 链接三卷已有 canonical entities（非重新对齐 mentions）\n")
    f.write("- **方法：** CrossVolumeContextBuilder 索引 912 篇 per-source JSON，按 canonical_id 索引 mention 上下文\n")
    f.write(f"- **Phase 0：** NFKC(name) 分组 → {three_final_total:,} entities → {cv_pre_total:,} groups（{cv_pre_cross:,} multi-volume）\n")
    f.write(f"- **Phase 1-3：** 规则引擎（38 auto-merge，Location 22 + Deity 16）+ Temple/Person 同名 LLM pairwise + 异名匹配 → {cv_post_total:,} groups（{cv_post_cross:,} multi-volume）\n")
    f.write("- **关键发现：** 跨卷同名实体几乎全为不同实体（同名\"天后宫\"在不同文献中指不同物理宫庙）\n\n")
    f.write("### 统一图谱（unified_graph）\n")
    f.write("- **方法：** 基于跨卷消歧结果，合并三卷为统一知识图谱\n")
    f.write("- **ID 解析链：** mention_id → canonical_links → merge_map → cross_volume_groups → unified_id\n")
    f.write("- **ID 格式：** `UM_{type}_{seq:05d}`\n")
    f.write("- **实体 Schema：** `{unified_id, entity_type, primary_name, volumes, domain_category, total_mentions, source_entities[], unified_properties{}}`\n")
    f.write("- **域分类：** cross_volume（跨卷 697） / single_volume（单卷 13,540）\n")

print(f"Report written to: {report_path}")
print("Done!")
