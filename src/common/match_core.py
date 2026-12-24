#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工标注评估的共用匹配核心。

集中定义「文本标准化」与「基准实体 ↔ 管线实体」的匹配规则，供各评估脚本复用，
避免同一口径在多处各写一份而分叉。

匹配规则
--------
1. 两者 entity_type 必须完全相同；
2. 名称各自标准化后（去换行、全角转半角、去空白、弯引号与破折号归一），
   判定是否互为子串（g in p 或 p in g）；
3. 仅当第 2 条不成立、且双方都带 char_start/char_end 时，改按字符区间判定，
   要求重叠长度不低于基准名称长度的 50%。

配对规则
--------
配对为一对一：一条管线实体至多被一条基准实体认领。配对总数取二分图最大匹配，
因此同一条管线实体不会因被多条基准实体命中而被重复计入 TP。
最大匹配同时使 TP 最大、FP 与 FN 最小，故 P／R／F1 三者同时取到该规则下的上界，
不存在「先给谁配」的顺序问题。
"""

import sys

__all__ = ['normalize', 'entity_candidates', 'first_candidate', 'max_matching']


def normalize(s):
    """统一标准化：去换行、全角转半角、弯引号转直引号、去空白。"""
    s = str(s).replace('\n', '')
    s = s.replace('‘', "'").replace('’', "'")
    s = s.replace('“', '"').replace('”', '"')
    s = s.replace('„', '"')
    s = s.replace('–', '-').replace('—', '--')
    result = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            result.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            result.append(' ')
        else:
            result.append(ch)
    s = ''.join(result)
    return s.replace(' ', '').replace('　', '')


def entity_candidates(gold_e, pipe_ems):
    """返回基准实体 gold_e 可以匹配的全部管线实体下标（按管线顺序）。

    找不到任何候选时返回空列表。
    """
    g_type = gold_e.get('entity_type', '')
    g_name = normalize(gold_e.get('mention_text', gold_e.get('name', '')))
    if not g_type or not g_name:
        return []

    g_start = gold_e.get('char_start')
    g_end = gold_e.get('char_end')
    if g_start is None or g_end is None:
        g_start = g_end = -1
    g_len = max(1, (g_end - g_start) if (g_start >= 0 and g_end >= 0) else 1)

    out = []
    for i, pe in enumerate(pipe_ems):
        if pe.get('entity_type', '') != g_type:
            continue
        p_name = normalize(pe.get('mention_text', pe.get('normalized_mention_text', '')))
        if not p_name:
            continue

        # 规则 2：互为子串
        if g_name in p_name or p_name in g_name:
            out.append(i)
            continue

        # 规则 3：字符区间重叠 >= 基准名称长度的 50%
        p_start = pe.get('char_start')
        p_end = pe.get('char_end')
        if p_start is None or p_end is None:
            p_start = p_end = -1
        if g_start >= 0 and p_start >= 0 and g_end >= 0 and p_end >= 0:
            overlap = max(0, min(g_end, p_end) - max(g_start, p_start))
            if overlap / g_len >= 0.5:
                out.append(i)
    return out


def first_candidate(gold_e, pipe_ems):
    """按管线顺序取第一条命中的管线实体；无命中返回 None。"""
    c = entity_candidates(gold_e, pipe_ems)
    return pipe_ems[c[0]] if c else None


def max_matching(adj, n_right):
    """二分图最大匹配（Kuhn 增广路）。

    参数
        adj     左侧各点的可连右侧下标表，adj[u] = [v, ...]
        n_right 右侧点个数

    返回 (配对数, match_right)，其中 match_right[v] 为右侧点 v 配到的左侧点下标，
    未配对为 -1。配对数即 TP。
    """
    n_left = len(adj)
    if n_left == 0 or n_right == 0:
        return 0, [-1] * n_right

    # 增广路深度不超过左侧点数，临时放宽递归上限，避免深链条触发 RecursionError
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, n_left + n_right + 100))
    match_right = [-1] * n_right

    def augment(u, seen):
        for v in adj[u]:
            if seen[v]:
                continue
            seen[v] = True
            w = match_right[v]
            if w == -1 or augment(w, seen):
                match_right[v] = u
                return True
        return False

    size = 0
    try:
        for u in range(n_left):
            if augment(u, bytearray(n_right)):
                size += 1
    finally:
        sys.setrecursionlimit(old_limit)
    return size, match_right
