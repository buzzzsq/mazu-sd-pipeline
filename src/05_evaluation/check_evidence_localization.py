# -*- coding: utf-8 -*-
"""证据定位与来源链贯通校验。

当前发布版中，13,279 条关系的两端提及均可解析至对应来源。
其中 13,244 条关系的证据可在全文定位（99.74%）：档案卷 100%、匾额卷 99.57%、
对联卷 99.64%。未定位的 35 条关系见 Supplementary Table S23。

判定口径
--------
1. **证据定位**：把关系的 `evidence_text` 与来源文献的 `transcribed_text` 都去掉
   全部空白字符（空格、换行、制表符）后，前者是否为后者的子串。
2. **端点同源**：关系的 `subject_mention_id` 与 `object_mention_id` 均可解析，
   并指向该条关系的来源篇目。
3. **端到端贯通**：同时满足证据定位和端点同源。

逐条关系按「卷 → 来源篇目 → 证据」三级回到原文，这三级的每一级都可能断链，
因此各项指标都从同一条关系记录出发计算。

数据来源
--------
    <发布包>/data/provenance/relation_evidence_public.jsonl
    <发布包>/data/provenance/entity_mentions_public.jsonl
    兼容历史发布包的 data/<卷>/{relation_assertions,entity_mentions}.jsonl。
    逐篇对齐结果 <来源篇目>.json 的 source_record.transcribed_text   原文

原文按 `--sources` 指定的目录逐篇查找；未指定时依次尝试工作根下的
`volume_disambiguation.<卷>.aligned` 与 `extraction.per_source`
（见 common/paths.py 的 DEFAULTS）。原文不随数据包发布，本校验需自备语料。

用法
----
    python src/05_evaluation/check_evidence_localization.py --root <工作根>
    python src/05_evaluation/check_evidence_localization.py --root <工作根> \\
        --sources <逐篇对齐结果目录> --out evidence_localization.csv
"""
import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.cli import bootstrap  # noqa: E402
from common.paths import p

VOLUMES = ("DA", "BE", "DL")
WS = re.compile(r"\s+")

# 失败类型粗分（对应 Supplementary Table S23 的人工分类）
MARKERS = ("【正文】", "【校記】", "【校记】")
ELLIPSES = ("...", "…", "……")


def strip_ws(s):
    """去掉全部空白字符，供子串判定使用。"""
    return WS.sub("", s or "")


def read_jsonl(path):
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def load_sources(sources_dirs):
    """逐篇读原文，返回 {source_id: transcribed_text}。"""
    text = {}
    for d in sources_dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            if f.stem in text:
                continue
            with f.open(encoding="utf-8-sig") as stream:
                record = json.load(stream).get("source_record") or {}
            full_text = record.get("transcribed_text")
            if isinstance(full_text, str) and full_text:
                source_id = record.get("source_id", f.stem)
                text.setdefault(source_id, full_text)
    return text


def classify(evidence, source_text):
    """给未定位的证据粗分类，供人工复核；不追求与 Table S23 逐条一致。"""
    if any(m in evidence for m in MARKERS):
        return "管线文本标记"
    if any(e in evidence for e in ELLIPSES):
        return "证据含省略写法"
    flat = strip_ws(evidence)
    if flat and any(flag in strip_ws(source_text) for flag in re.split(r"[。；！？\n]", flat) if len(flag) >= 6):
        return "跨段摘写"
    return "字符写法差异（繁简/异体）"


def main():
    root = bootstrap(description=__doc__)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--release", default=None,
                    help="发布包根目录，默认 <工作根>/release")
    ap.add_argument("--sources", type=Path, action="append",
                    help="逐篇对齐结果目录（可重复，须提供 source_record.transcribed_text）")
    ap.add_argument("--out", default=None, help="把逐条失败清单写成 CSV")
    ap.add_argument("--show", type=int, default=10, help="屏幕上打印的失败条数，默认 10")
    args = ap.parse_args()

    release = Path(args.release) if args.release else p("release")

    if args.sources:
        shared_sources = load_sources(args.sources)
        sources = {v: shared_sources for v in VOLUMES}
    else:
        sources = {
            v: load_sources([p("volume_disambiguation.%s.aligned" % v), p("extraction.per_source")])
            for v in VOLUMES
        }
    print("发布包 : %s" % release)

    provenance = release / "data/provenance"
    relation_sets = {v: [] for v in VOLUMES}
    if provenance.is_dir():
        mentions = {m["mention_id"]: m["source_id"]
                    for m in read_jsonl(provenance / "entity_mentions_public.jsonl")}
        relation_rows = read_jsonl(provenance / "relation_evidence_public.jsonl")
        for row in relation_rows:
            relation_sets[row["volume"]].append(row)
    else:
        mentions = {}
        for v in VOLUMES:
            directory = release / "data" / v
            relation_sets[v] = list(read_jsonl(directory / "relation_assertions.jsonl"))
            for m in read_jsonl(directory / "entity_mentions.jsonl"):
                mentions[m["mention_id"]] = m["source_id"]

    missing = sorted({row["source_id"] for v in VOLUMES for row in relation_sets[v]
                      if row["source_id"] not in sources[v]})
    if missing:
        ap.error(f"缺少 {len(missing)} 篇完整转录文本（例如 {', '.join(missing[:3])}）。"
                 "用 --sources 指定逐篇对齐 JSON 目录。")

    compact = {sid: strip_ws(sources[v][sid])
               for v in VOLUMES for sid in {row["source_id"] for row in relation_sets[v]}}
    rows = []
    total = located = resolved = chained = 0
    for v in VOLUMES:
        n = ok = ok_refs = ok_chain = 0
        for r in relation_sets[v]:
            n += 1
            sid = r.get("source_id")
            ev = r.get("evidence_text") or ""
            tr = sources[v].get(sid, "")
            normalized = strip_ws(ev)
            hit = bool(normalized) and normalized in compact[sid]
            refs_ok = (mentions.get(r.get("subject_mention_id")) == sid
                       and mentions.get(r.get("object_mention_id")) == sid)
            if hit:
                ok += 1
            if refs_ok:
                ok_refs += 1
            if hit and refs_ok:
                ok_chain += 1
            else:
                rows.append({
                    "volume": v,
                    "relation_id": r.get("relation_id"),
                    "source_id": sid,
                    "predicate": r.get("predicate"),
                    "evidence_located": "yes" if hit else "no",
                    "mention_refs_resolved": "yes" if refs_ok else "no",
                    "reason": "" if hit else classify(ev, tr),
                    "evidence_text": ev,
                })
        total += n
        located += ok
        resolved += ok_refs
        chained += ok_chain
        print("  %s  关系 %5d  证据可定位 %5d  %.2f%%  端点同源 %5d  端到端贯通 %5d  %.2f%%"
              % (v, n, ok, 100.0 * ok / n if n else 0.0,
                 ok_refs, ok_chain, 100.0 * ok_chain / n if n else 0.0))

    print("\n合计 %d 条，证据可定位 %d 条（%.2f%%），端点同源 %d 条，端到端贯通 %d 条（%.2f%%）"
          % (total, located, 100.0 * located / total if total else 0.0,
             resolved, chained, 100.0 * chained / total if total else 0.0))

    fails = [r for r in rows if r["evidence_located"] == "no"]
    if fails:
        print("\n未定位 %d 条，自动粗分类（仅供复核定位，与 Supplementary Table S23 的人工分类口径不同）："
              % len(fails))
        counts = {}
        for r in fails:
            counts[r["reason"]] = counts.get(r["reason"], 0) + 1
        for k, c in sorted(counts.items(), key=lambda kv: -kv[1]):
            print("    %-24s %d" % (k, c))
        for r in fails[:args.show]:
            print("    - %s  %s  证据：%s" % (r["relation_id"], r["reason"], r["evidence_text"][:60]))

    if args.out:
        out = Path(args.out)
        with io.open(out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                               ["volume", "relation_id", "source_id", "predicate",
                                "evidence_located", "mention_refs_resolved", "reason", "evidence_text"])
            w.writeheader()
            w.writerows(rows)
        print("\n逐条写入 %s（%d 行）" % (out, len(rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
