# -*- coding: utf-8 -*-
"""由 schema 生成中英并列的数据字典（Markdown）。

对应补充材料 Table S2 的交付物 `data_dictionary`（「字段说明｜逐字段含义与取值」）。
字段说明取自 schema 各属性的 `description`（中文）与 `description_en`（英文），
因此字典与 schema 始终一致——改 schema 后重跑本脚本即可同步。

覆盖三层标识体系：mention 层（mention_id）、单卷 canonical 层（canonical_id）、
跨卷 unified 层（entities_unified_id）。

用法
----
    python src/04_unified_graph/generate_data_dictionary.py --root <工作根>
    # 指定 schema 与输出位置
    python src/04_unified_graph/generate_data_dictionary.py --root <工作根> \\
        --schema workspace/extraction/Schema/mazu_scidata_schema.json \\
        --out release/data/data_dictionary.md
"""
import argparse
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.cli import bootstrap  # noqa: E402
from common.paths import p

LAYERS = [
    ("mention 层 · 实体提及 entityMentionBase", "entityMentionBase"),
    ("mention 层 · 关系断言 relationAssertion", "relationAssertion"),
    ("canonical 层 · 规范实体 canonicalEntityBase", "canonicalEntityBase"),
    ("canonical 层 · 规范链接 canonicalLink", "canonicalLink"),
    ("unified 层 · 统一实体 unifiedEntity", "unifiedEntity"),
    ("unified 层 · 统一关系 unifiedRelation", "unifiedRelation"),
    ("unified 层 · 提及链接 unifiedLink", "unifiedLink"),
    ("来源文献条目 sourceRecord", "sourceRecord"),
]


def type_of(d):
    if "$ref" in d:
        return d["$ref"].split("/")[-1]
    t = d.get("type")
    if isinstance(t, list):
        t = "\\|".join(t)
    if d.get("enum"):
        return "enum: " + " / ".join("`%s`" % x for x in d["enum"])
    return t or ""


def main():
    root = bootstrap(description=__doc__)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--schema", default=None,
                    help="schema 路径，默认取工作根下 extraction.schema 里的 mazu_scidata_schema.json")
    ap.add_argument("--out", default=None,
                    help="输出路径，默认 <工作根>/release/data/data_dictionary.md")
    args = ap.parse_args()

    schema_path = Path(args.schema) if args.schema else p('extraction.schema', 'mazu_scidata_schema.json')
    if not schema_path.is_file():
        raise SystemExit("找不到 schema：%s（可用 --schema 指定）" % schema_path)
    out = Path(args.out) if args.out else p('release') / "data" / "data_dictionary.md"

    S = json.loads(io.open(schema_path, encoding="utf-8").read())
    D = S.get("$defs") or {}

    md = ["# 数据字典 / Data Dictionary", "",
          "本表逐字段说明发布数据的字段含义与取值，字段定义由 `mazu_scidata_schema.json` 生成，",
          "覆盖 mention 层（mention_id）、单卷 canonical 层（canonical_id）与跨卷 unified 层（entities_unified_id）三层标识体系。",
          "",
          "This dictionary documents every field of the released data. Field definitions are generated from",
          "`mazu_scidata_schema.json` and cover the three-tier identifier system: mention level (`mention_id`),",
          "volume-level canonical entities (`canonical_id`), and cross-volume unified entities (`entities_unified_id`).",
          ""]

    et = (D.get("entityType") or {}).get("enum")
    if et:
        md += ["## 实体类型 / Entity types（%d 类）" % len(et), "",
               "| 取值 / Value |", "| --- |"] + ["| `%s` |" % x for x in et] + [""]

    n_field = 0
    for title, name in LAYERS:
        d = D.get(name)
        if not d:
            continue
        props = d.get("properties") or {}
        req = set(d.get("required") or [])
        md += ["## %s" % title, "",
               "| 字段 / Field | 必填性 | 类型 / Type | 说明 | Description |",
               "| --- | --- | --- | --- | --- |"]
        for k, v in props.items():
            zh = (v.get("description") or "").replace("\n", " ").strip()
            en = (v.get("description_en") or "").replace("\n", " ").strip()
            md.append("| `%s` | %s | %s | %s | %s |"
                      % (k, "必填" if k in req else "可选", type_of(v), zh, en))
            n_field += 1
        md.append("")

    with io.open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")
    print("schema : %s" % schema_path)
    print("写出   : %s（%d 个字段）" % (out, n_field))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
