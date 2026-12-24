# -*- coding: utf-8 -*-
"""发布边界导出：把 15 阶段的三份冻结文件转成发布口径的文件名与字段名。

方案 A：只改发布边界，管线内部与冻结数据一个字节不动。
  文件名：unified_entities/unified_relations/unified_links.jsonl
        → entities_unified/relations_unified/links_unified.jsonl
  字段名：unified_id → entities_unified_id（实体表主键 + 链接表里的同名字段）
  不动：subject_unified_id、object_unified_id、cross_volume_group_id

保留其余字段值和记录顺序。
"""
import argparse
import json
import hashlib
from pathlib import Path

# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import bootstrap as _bootstrap
from common.paths import p

_SD = _bootstrap()

# (源文件, 发布文件, [(旧字段, 新字段), ...])
JOBS = [
    ("unified_entities.jsonl", "entities_unified.jsonl", [("unified_id", "entities_unified_id")]),
    ("unified_relations.jsonl", "relations_unified.jsonl", []),
    ("unified_links.jsonl", "links_unified.jsonl", [("unified_id", "entities_unified_id")]),
]


def md5(p):
    return hashlib.md5(p.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=p("unified_graph.data"))
    parser.add_argument("--output", type=Path, default=p("release.data") / "unified")
    args = parser.parse_args()
    for source, _, _ in JOBS:
        if not (args.source / source).is_file():
            parser.error(f"Missing unified graph records: {args.source / source}")
    args.output.mkdir(parents=True, exist_ok=True)
    report = []
    for src_name, out_name, renames in JOBS:
        src = args.source / src_name
        out = args.output / out_name
        ren = dict(renames)
        n = 0
        with open(src, encoding="utf-8") as fi, open(out, "w", encoding="utf-8", newline="\n") as fo:
            for line in fi:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if ren:
                    rec = {ren.get(k, k): v for k, v in rec.items()}
                fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
        report.append((src_name, out_name, n, md5(src), md5(out)))
    for src_name, out_name, n, h1, h2 in report:
        print("%-26s -> %-26s %6d 行  源 %s  出 %s" % (src_name, out_name, n, h1[:8], h2[:8]))
    return report


if __name__ == "__main__":
    main()
