# -*- coding: utf-8 -*-
"""核验或重建发布包 manifest，兼容旧式分卷清单。

当前发布包使用根目录 manifest.json，递归登记包内其余所有文件。
旧式工作根使用 data/manifest.json 和三卷分清单。

用法
----
    python src/07_release_export/rebuild_manifest.py --root <工作根>
    python src/07_release_export/rebuild_manifest.py --root <工作根> --note "说明文字"
"""
import argparse
import collections
import hashlib
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.cli import bootstrap  # noqa: E402
from common.paths import p

VOLUMES = ("DA", "BE", "DL")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def nlines(p):
    with io.open(p, encoding="utf-8") as f:
        return sum(1 for l in f if l.strip())


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(path, obj):
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def root_manifest(release, verify, note):
    """Compare every entry in the current layout, or refresh an existing manifest."""
    path = release / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    recorded = {entry["path"]: entry for entry in manifest["files"]}
    files = []
    for item in sorted(release.rglob("*")):
        if item.is_symlink():
            raise ValueError(f"Unexpected symlink in release: {item}")
        if item.is_file() and item != path:
            relative = item.relative_to(release).as_posix()
            entry = dict(recorded.get(relative, {}), path=relative, bytes=item.stat().st_size, sha256=sha256(item))
            if item.suffix == ".jsonl" and "records" in entry:
                entry["records"] = nlines(item)
            elif "record_array" in entry:
                payload = json.loads(item.read_text(encoding="utf-8-sig"))
                entry["records"] = len(payload[entry["record_array"]])
            files.append(entry)
    sizes = sum(entry["bytes"] for entry in files)
    if verify:
        actual = {entry["path"]: entry for entry in files}
        mismatches = sorted(key for key in actual.keys() | recorded.keys()
                            if actual.get(key) != recorded.get(key))
        totals_match = (len(manifest["files"]) == len(recorded) == manifest["file_count"] == len(files)
                        and sizes == manifest["total_bytes"])
        if mismatches or not totals_match:
            print(f"Manifest mismatch. Paths: {', '.join(mismatches) or 'none'}. Totals match: {totals_match}.")
            return 1
        print(f"Manifest: {len(files)} files verified by size and SHA-256.")
        return 0

    manifest.update(files=files, file_count=len(files), total_bytes=sizes, updated_at=now())
    if note and note not in manifest.setdefault("revision_notes", []):
        manifest["revision_notes"].append(note)
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)
    return root_manifest(release, True, None)


def main():
    root = bootstrap(description=__doc__)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--release", default=None, help="发布包根目录，默认 <工作根>/release")
    ap.add_argument("--note", default=None, help="追加到 revision_notes 的说明")
    ap.add_argument("--verify", action="store_true", help="核对发布包根目录 manifest.json，不写入")
    args = ap.parse_args()

    rel = Path(args.release) if args.release else p('release')
    if (rel / "manifest.json").is_file():
        return root_manifest(rel, args.verify, args.note)
    if args.verify:
        ap.error("找不到当前发布包的根目录 manifest.json")
    data = rel / "data"
    if not data.is_dir():
        raise SystemExit("找不到发布数据目录：%s" % data)

    # ── 三卷分清单 ──
    vol_man = {}
    for v in VOLUMES:
        vp = data / v
        if not vp.is_dir():
            continue
        mp = vp / "manifest.json"
        m = json.loads(io.open(mp, encoding="utf-8").read()) if mp.is_file() else collections.OrderedDict(
            [("volume", v), ("release_scope", "structured_data_and_short_evidence_only"),
             ("contains_full_transcribed_text", False)])
        files = []
        for name in sorted(p.name for p in vp.iterdir() if p.is_file() and p.name != "manifest.json"):
            fp = vp / name
            files.append(collections.OrderedDict([
                ("name", name), ("records", nlines(fp)),
                ("bytes", fp.stat().st_size), ("sha256", sha256(fp)),
            ]))
        m["volume"] = v
        m["files"] = files
        m["manifest_excludes_itself"] = True
        m["updated_at"] = now()
        if args.note:
            m.setdefault("revision_notes", [])
            if args.note not in m["revision_notes"]:
                m["revision_notes"].append(args.note)
        dump(mp, m)
        vol_man[v] = m
        print("  卷 %s：%d 个文件" % (v, len(files)))

    # ── 总清单 ──
    mp = data / "manifest.json"
    M = json.loads(io.open(mp, encoding="utf-8").read()) if mp.is_file() else collections.OrderedDict()
    files = []
    for name in sorted(p.name for p in data.iterdir() if p.is_file() and p.name != "manifest.json"):
        fp = data / name
        files.append(collections.OrderedDict([
            ("name", name), ("bytes", fp.stat().st_size), ("sha256", sha256(fp)),
        ]))
    M["files"] = files
    M["volumes"] = [
        collections.OrderedDict([
            ("volume", v), ("dir", v),
            ("files", [collections.OrderedDict([("name", f["name"]), ("records", f["records"]),
                                                ("bytes", f["bytes"]), ("sha256", f["sha256"])])
                       for f in vol_man[v]["files"]]),
            ("manifest_bytes", (data / v / "manifest.json").stat().st_size),
            ("manifest_sha256", sha256(data / v / "manifest.json")),
        ]) for v in vol_man
    ]
    M["manifest_excludes_itself"] = True
    M["updated_at"] = now()
    if args.note:
        M.setdefault("revision_notes", [])
        if args.note not in M["revision_notes"]:
            M["revision_notes"].append(args.note)
    dump(mp, M)
    print("  总清单：%d 个统一层文件" % len(files))

    # ── 自校 ──
    ok = bad = 0
    for f in M["files"]:
        fp = data / f["name"]
        good = fp.stat().st_size == f["bytes"] and sha256(fp) == f["sha256"]
        ok, bad = ok + good, bad + (not good)
    for vol in M["volumes"]:
        for f in vol["files"]:
            fp = data / vol["dir"] / f["name"]
            good = (fp.stat().st_size == f["bytes"] and sha256(fp) == f["sha256"]
                    and nlines(fp) == f["records"])
            ok, bad = ok + good, bad + (not good)
    print("  自校：一致 %d，不一致 %d" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
