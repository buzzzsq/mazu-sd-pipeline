# -*- coding: utf-8 -*-
"""Time 实体名称 → E52/E49 分流解析器。

规则（用户已确认）：
  - 名称含 4 位年份      → E52 Time-Span（P81=P82=年份，直接提取）
  - 年号+序数（可带朝代/皇帝前缀）→ E52 Time-Span（查 era_start_year.json 换算，年份=起始年+序数-1）
  - 其余（朝代名/年间/复合/相对/干支/纯日月等）→ E49 Time Appellation（原样保留）

安全原则：表内查不到、序数解析失败、换算越界 → 一律落回 E49，绝不硬编可疑数字。
原文时间文本始终保留在 ex:hasPrimaryName，数值仅为附加解析层。
"""
import json
import os
import re

# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

# 年号起始年表在 extraction/Schema/era_start_year.json；PROJECT_ROOT 由 --root 派生。
PROJECT_ROOT = str(_bootstrap())
ERA_PATH = os.path.join(PROJECT_ROOT, str(p('extraction')), 'Schema', 'era_start_year.json')

_ERA_DICT = None
_SIMPLIFIED = None
_AMBIGUOUS = None


def load_eras(path=ERA_PATH):
    """惰性加载年号表。"""
    global _ERA_DICT, _SIMPLIFIED, _AMBIGUOUS
    if _ERA_DICT is not None:
        return _ERA_DICT
    with open(path, encoding='utf-8') as f:
        cfg = json.load(f)
    _ERA_DICT = cfg['eras']
    _SIMPLIFIED = cfg.get('simplified_variants', {})
    _AMBIGUOUS = cfg.get('ambiguous_notes', {})
    return _ERA_DICT


_CN = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
       '六': 6, '七': 7, '八': 8, '九': 9, '元': 1, '〇': 0, '零': 0}


def parse_ordinal(s):
    """中文数字序数 → int。处理 十/百 位置与「十有」（=十）写法。"""
    s = s.replace('十有', '十').replace('拾有', '十').replace('十有三', '十三').replace('十有四', '十四').replace('十有五', '十五')
    total = 0
    if '百' in s:
        p = s.index('百')
        total += (_CN.get(s[p - 1], 1) * 100 if p > 0 and s[p - 1] in _CN else 100)
        s = s[p + 1:]
    if '十' in s:
        p = s.index('十')
        total += (_CN.get(s[p - 1], 1) * 10 if p > 0 and s[p - 1] in _CN else 10)
        s = s[p + 1:]
    if s and s[0] in _CN:
        total += _CN[s[0]]
    return total if total else 1


def _find_era(prefix):
    """在带朝代/皇帝前缀的串中找最长匹配年号；含简化字转繁体后再找。"""
    eras = load_eras()
    cand = list(eras) + [k for k in _SIMPLIFIED if k not in eras]
    for era in sorted(cand, key=len, reverse=True):
        if era in prefix:
            return _SIMPLIFIED.get(era, era)
    return None


def resolve(name):
    """返回 (class, year, detail)。class ∈ {'E52','E49'}；E52 时 year 为换算年份。"""
    load_eras()
    s = (name or '').strip()
    if not s:
        return ('E49', None, '空名称')

    # ① 含 4 位年份 → 直接提取
    m = re.search(r'(\d{4})', s)
    if m:
        return ('E52', int(m.group(1)), f'4位年份直接提取:{m.group(1)}')

    # ② 年号+序数（十有 预处理：道光十有五年 → 道光十五年）
    s2 = s.replace('十有', '十')
    mm = re.search(r'([一-鿿]+?)([一二三四五六七八九十百两]+|元)年', s2)
    if mm:
        prefix, ords = mm.group(1), mm.group(2)
        era = _find_era(prefix)
        if era:
            start = load_eras()[era]
            yr = start + parse_ordinal(ords) - 1
            if yr < start:
                return ('E49', None, f'{era}换算越界:{yr}')
            note = f'{era}{ords}→{yr}'
            if era in _AMBIGUOUS:
                note += '（歧义:' + _AMBIGUOUS[era] + '）'
            return ('E52', yr, note)
        return ('E49', None, f'年号未收录:{prefix}+{ords}')

    # ③ 其余 → E49
    return ('E49', None, '无年份/无年号')


def resolve_batch(times):
    """对 Time 实体列表批量分流，返回统计与逐条结果。"""
    load_eras()
    stats = {'E52': 0, 'E49': 0}
    e52_year = 0   # 4位年份直接提取
    e52_era = 0    # 年号换算
    rows = []
    used_eras = {}
    for e in times:
        cls, yr, note = resolve(e.get('primary_name'))
        stats[cls] += 1
        if cls == 'E52':
            if '年号' in note or '→' in note and not note.startswith('4位'):
                e52_era += 1
                if '→' in note:
                    m = re.search(r'([一-鿿]{2,4}?)(?:[一二三四五六七八九十百两]+|元)→(\d{4})', note)
                    if m:
                        used_eras[m.group(1)] = used_eras.get(m.group(1), 0) + 1
            else:
                e52_year += 1
        rows.append({'unified_id': e.get('unified_id'), 'name': e.get('primary_name'),
                     'class': cls, 'year': yr, 'note': note})
    stats['E52_4位年份'] = e52_year
    stats['E52_年号换算'] = e52_era
    return stats, rows, used_eras
