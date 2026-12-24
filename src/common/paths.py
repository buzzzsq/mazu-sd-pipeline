# -*- coding: utf-8 -*-
"""路径登记表 —— 全仓库唯一的目录名出处。

各脚本按逻辑名取路径，不写死任何具体目录名。默认布局见 DEFAULTS；
工作根下若有 `paths.json`，其中同名键会覆盖默认值。

用法
----
    from common.cli import bootstrap
    from common.paths import p

    root = bootstrap()
    d = p("extraction")                  # -> <工作根>/extraction
    d = p("extraction.per_source")       # -> <工作根>/extraction/data/processed/per_source
    d = p("volume_disambiguation.BE.aligned")   # -> <工作根>/volume_disambiguation/BE/aligned

`paths.json`（放在工作根下）形如：

    {
      "extraction":            "/data/mazu/extraction",
      "extraction.per_source": "/data/mazu/extraction/data/processed/per_source"
    }

值可为相对工作根的路径（用 `/` 分隔）或绝对路径。只列需要改的键即可。
"""
import json
from pathlib import Path

# 逻辑名 -> 相对工作根的默认路径
DEFAULTS = {
    # ── 阶段目录 ──
    "extraction": "extraction",
    "volume_disambiguation": "volume_disambiguation",
    "cross_volume": "cross_volume",
    "unified_graph": "unified_graph",
    "annotation": "annotation",
    "application": "application",
    "release": "release",

    # ── 抽取阶段 ──
    "extraction.raw": "extraction/data/raw",
    "extraction.per_source": "extraction/data/processed/per_source",
    "extraction.per_source_pre": "extraction/data/processed/per_source_pre",
    "extraction.prompts": "extraction/prompts",
    "extraction.schema": "extraction/Schema",
    "extraction.config": "extraction/config",

    # ── 卷内消歧（按卷分子目录）──
    "volume_disambiguation.DA": "volume_disambiguation/DA",
    "volume_disambiguation.DA.aligned": "volume_disambiguation/DA/aligned",
    "volume_disambiguation.DA.release": "volume_disambiguation/DA/release",
    "volume_disambiguation.BE": "volume_disambiguation/BE",
    "volume_disambiguation.BE.aligned": "volume_disambiguation/BE/aligned",
    "volume_disambiguation.BE.release": "volume_disambiguation/BE/release",
    "volume_disambiguation.DL": "volume_disambiguation/DL",
    "volume_disambiguation.DL.aligned": "volume_disambiguation/DL/aligned",
    "volume_disambiguation.DL.per_source": "volume_disambiguation/DL/per_source",
    "volume_disambiguation.DL.release": "volume_disambiguation/DL/release",

    # ── 跨卷消歧 ──
    "cross_volume.groups": "cross_volume/data/aligned/global",
    "cross_volume.release": "cross_volume/reports/disambiguation",

    # ── 统一图谱 ──
    "unified_graph.data": "unified_graph/data",
    "unified_graph.reports": "unified_graph/reports",

    # ── 发布 ──
    "release.data": "release/data",

    # ── 应用验证 ──
    "application.cidoc_interop": "application/cidoc_interop",
}

CONFIG_NAME = "paths.json"
_cache = {}


def load(root):
    """读工作根下的 paths.json 并与默认值合并，返回 {逻辑名: 路径字符串}。"""
    key = str(root)
    if key in _cache:
        return _cache[key]
    merged = dict(DEFAULTS)
    cfg = Path(root) / CONFIG_NAME
    if cfg.is_file():
        try:
            user = json.loads(cfg.read_text(encoding="utf-8"))
        except Exception as e:
            raise SystemExit("读取 %s 失败：%s" % (cfg, e))
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            raise SystemExit("%s 含未登记的名字：%s\n如需新增，请先加到 common/paths.py 的 DEFAULTS。"
                             % (cfg, ", ".join(sorted(unknown))))
        merged.update(user)
    _cache[key] = merged
    return merged


def p(name, *parts, root=None):
    """按逻辑名取路径，可再拼子路径片段。

    Args:
        name:  DEFAULTS 中的逻辑名
        *parts: 追加在后面的子路径片段
        root:  工作根；省略则用 common.cli 已解析的结果
    """
    if name not in DEFAULTS:
        raise SystemExit("未登记的逻辑名 %r。可用：%s\n（要新增请改 common/paths.py 的 DEFAULTS）"
                         % (name, ", ".join(sorted(DEFAULTS))))
    if root is None:
        from common.cli import _CACHED_ROOT
        root = _CACHED_ROOT
    if root is None:
        raise SystemExit("尚未解析工作根：请先调用 common.cli.bootstrap()，或把 root= 传给 p()。")
    raw = load(root)[name]
    path = Path(raw)
    if not path.is_absolute():
        path = Path(root) / raw
    for seg in parts:
        path = path / seg
    return path


def describe(root):
    """返回 [(逻辑名, 绝对路径, 是否存在)]，供 --help 与自检打印。"""
    out = []
    for k in sorted(load(root)):
        path = p(k, root=root)
        out.append((k, str(path), path.is_dir()))
    return out
