"""Shared helpers for the Mazu Scientific Data extraction pipeline."""

from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import hashlib
import http.client
import json
import os
import random
import re
import socket
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from mazu_rules import (
        AUTHORSHIP_PREDICATE_ALIASES,
        DONATION_PREDICATE_ALIASES,
        ENTITY_TYPES,
        INVALID_PREDICATE_REWRITE_RULES,
        PLAQUE_COUPLET_SOURCE_TYPES,
        RAW_PROPERTY_ALIASES,
        RAW_PROPERTY_KEYS,
        RELATION_PREDICATES,
        RELATION_TYPE_RULES,
        append_schema_contract_to_prompt,
        guess_source_type,
    )
except ImportError:  # pragma: no cover - supports package-style imports.
    from .mazu_rules import (
        AUTHORSHIP_PREDICATE_ALIASES,
        DONATION_PREDICATE_ALIASES,
        ENTITY_TYPES,
        INVALID_PREDICATE_REWRITE_RULES,
        PLAQUE_COUPLET_SOURCE_TYPES,
        RAW_PROPERTY_ALIASES,
        RAW_PROPERTY_KEYS,
        RELATION_PREDICATES,
        RELATION_TYPE_RULES,
        append_schema_contract_to_prompt,
        guess_source_type,
    )


# ── 工作根目录：命令行 --root，或环境变量 MAZU_SD_ROOT ──────────────────────
import os as _os, sys as _sys
_SRC = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
for _d in (_SRC, _os.path.join(_SRC, 'common'), _os.path.join(_SRC, '01_extraction')):
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
from common.cli import project_root as _project_root

# 抽取工作区默认目录名（工作根下的这一层）。换布局时用 --workspace 指定，
# 或在工作根的 paths.json 里改 "extraction" 一项。
DEFAULT_WORKSPACE = "extraction"


def _derive_paths(workspace: Path) -> Dict[str, Any]:
    """全部路径常量都由抽取工作区根目录派生，便于用 --root 切换。"""
    r = Path(workspace)
    return {
        "ROOT": r,
        "RAW_TEXT": r / "data" / "raw" / "mazu_DA.txt",
        "PER_SOURCE_DIR": r / "data" / "processed" / "per_source",
        "GLOBAL_DIR": r / "data" / "processed" / "global",
        "RELEASE_DIR": r / "data" / "release",
        "PROMPTS_DIR": r / "prompts",
        "SCHEMA_PATH": r / "Schema" / "mazu_scidata_schema.json",
        "CONFIG_PATH": r / "config" / "extraction_config.local.json",
        "CONFIG_TEMPLATE_PATH": r / "config" / "extraction_config.template.json",
        "DEFAULT_KEY_FILE": r / "llm" / "key.txt",
        "ERROR_DIR": r / "reports" / "errors",
        "MONITOR_DIR": r / "reports" / "run_monitor",
        "PATCH_DIR": r / "reports" / "stage_patches",
        "AUTO_REPAIR_DIR": r / "reports" / "auto_repair",
    }


# 模块导入时的初始值：没有 --root/MAZU_SD_ROOT 时按「当前目录 + 默认工作区」猜一个，
# 不报错，好让别的脚本能 import 本模块的校验函数；真正跑管线必须走 main()，
# 那里会用 --root 重新落定。
ROOT = Path(_os.environ.get("MAZU_SD_ROOT") or _os.getcwd()) / DEFAULT_WORKSPACE
globals().update(_derive_paths(ROOT))


def set_root(sd_root=None, workspace: Optional[str] = None, per_source_dir=None) -> None:
    """按 SD 工作根（+ 工作区目录名）重算全部路径常量。

    Args:
        sd_root:         SD 工作根，即含各阶段目录（见 common/paths.py）的那一层。
        workspace:       工作区目录名，默认 DEFAULT_WORKSPACE。
        per_source_dir:  覆盖 per_source 目录（相对工作根或绝对路径）。
    """
    ws = Path(sd_root) / (workspace or DEFAULT_WORKSPACE)
    globals().update(_derive_paths(ws))
    if per_source_dir:
        p = Path(per_source_dir)
        globals()["PER_SOURCE_DIR"] = p if p.is_absolute() else ROOT / p
DEEPSEEK_MODEL_VARIANTS = {
    "flash": "deepseek-v4-flash",
    "pro": "deepseek-v4-pro",
}


class RemoteLLMError(RuntimeError):
    """Remote model call failed with a classified, auditable reason."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "deepseek",
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        retryable: bool = False,
        quota_exhausted: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.error_code = error_code
        self.retryable = retryable
        self.quota_exhausted = quota_exhausted


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def optional_positive_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def append_jsonl(path: Path, row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def append_request_attempt(row: Dict[str, Any]) -> None:
    append_jsonl(ERROR_DIR / "remote_request_attempts.jsonl", row)


def append_monitor_event(row: Dict[str, Any]) -> None:
    append_jsonl(MONITOR_DIR / "remote_call_events.jsonl", row)


def print_monitor_event(row: Dict[str, Any]) -> None:
    try:
        print(json.dumps(row, ensure_ascii=False, separators=(",", ":")), flush=True)
    except OSError:
        # On Windows, stdout can become invalid after a parent tool times out.
        # Monitoring must remain file-backed and must not crash the extraction.
        return


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    config_path = Path(path) if path else CONFIG_PATH
    if not config_path.exists():
        config_path = CONFIG_TEMPLATE_PATH
    return read_json(config_path)


def load_key_file(path: Optional[str]) -> Dict[str, str]:
    """Read local credentials without printing or persisting them elsewhere.

    Supported formats:
    - JSON object: {"DEEPSEEK_API_KEY": "..."}
    - env lines: DEEPSEEK_API_KEY=...
    - one plain non-empty line: used as DeepSeek API key
    - legacy two-line key file: first line Qianfan, second line DeepSeek; second line is used
    """
    if not path:
        return {}
    key_path = Path(path)
    if not key_path.is_absolute():
        key_path = ROOT / key_path
    if not key_path.exists():
        return {}
    text = key_path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    parsed: Dict[str, str] = {}
    if text.startswith("{"):
        data = json.loads(text)
        for key, value in data.items():
            if value is not None:
                parsed[str(key)] = str(value).strip()
        return parsed
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if all("=" in line for line in lines):
        for line in lines:
            key, value = line.split("=", 1)
            parsed[key.strip()] = value.strip().strip('"').strip("'")
        return parsed
    if lines:
        # Backward compatible with the old project convention:
        # line 1 = Qianfan, line 2 = DeepSeek. Now all stages use DeepSeek,
        # so prefer line 2 when present; otherwise use the single line.
        deepseek_key = lines[1] if len(lines) >= 2 else lines[0]
        parsed["DEEPSEEK_API_KEY"] = deepseek_key
        parsed["DEEPSEEK_KEY"] = deepseek_key
    return parsed


def credential_value(names: Iterable[str], file_values: Dict[str, str]) -> Optional[str]:
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
        if file_values.get(name):
            return file_values[name]
    return None


def stage_config(config: Dict[str, Any], stage: str) -> Dict[str, Any]:
    stages = config.get("stages", {})
    if stage in stages:
        merged = dict(config)
        merged.update(stages[stage])
        return merged
    legacy_key = f"{stage}_model"
    merged = dict(config)
    if legacy_key in config:
        merged["model"] = config[legacy_key]
    return merged


def resolve_deepseek_model(cfg: Dict[str, Any]) -> str:
    variant = str(
        cfg.get("deepseek_model_variant")
        or cfg.get("model_variant")
        or os.environ.get("DEEPSEEK_MODEL_VARIANT")
        or "flash"
    ).strip().lower()
    return DEEPSEEK_MODEL_VARIANTS.get(variant, str(cfg.get("model") or "deepseek-chat"))


def default_prompt_for_stage(stage: str) -> Path:
    mapping = {
        "stage1": PROMPTS_DIR / "stage1_extraction_prompt.txt",
        "stage2": PROMPTS_DIR / "stage2_review_prompt.txt",
        "stage3": PROMPTS_DIR / "stage3_adjudication_prompt.txt",
    }
    return mapping.get(stage, PROMPTS_DIR / "stage1_extraction_prompt.txt")


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def parse_llm_json(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        raise json.JSONDecodeError("Empty model output", text, 0)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL)
    if fence:
        return json.loads(fence.group(1))
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(stripped[start : end + 1])
    raise json.JSONDecodeError("No JSON object found in model output", text, 0)


def normalize_extraction_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Make model output closer to the project schema without changing semantics."""
    source = payload.get("source_record", {})
    text = source.get("transcribed_text", "")
    source_id = source.get("source_id")
    enrich_records(payload)
    for ent in payload.get("entity_mentions", []):
        if ent.get("mention_text"):
            ent["normalized_mention_text"] = ent.get("mention_text")
        normalize_raw_properties(ent)
        repair_entity_offset(text, ent)
    for rel in payload.get("relation_assertions", []):
        repair_relation_offset(text, rel)
    return payload


def enrich_records(payload: Dict[str, Any]) -> None:
    source = payload.get("source_record", {})
    source_id = source.get("source_id")
    page_or_folio = source.get("page_id")
    page_start = source.get("page_start")
    page_end = source.get("page_end")
    mentions = payload.get("entity_mentions", [])
    mention_by_text: Dict[str, str] = {}
    created_at = utc_now()
    for idx, ent in enumerate(mentions, start=1):
        ent.setdefault("mention_id", f"EM_{source_id}_{idx:04d}")
        ent.setdefault("source_id", source_id)
        ent.setdefault("page_id", page_or_folio)
        ent.setdefault("page_start", page_start)
        ent.setdefault("page_end", page_end)
        ent.setdefault("normalized_mention_text", ent.get("mention_text"))
        ent.setdefault("sentence_index", None)
        ent.setdefault("raw_properties", {})
        ent.setdefault("extraction_method", "LLM")
        ent.setdefault("extraction_tool", "stage_llm")
        ent.setdefault("extraction_tool_version", "prompt_minimal_v1.0")
        ent.setdefault("extraction_confidence", ent.get("confidence", 0.0))
        ent.setdefault("created_at", created_at)
        ent.setdefault("creator_id", "llm")
        ent.setdefault("validation_status", "machine_only")
        ent.setdefault("note", None)
        ent.setdefault("x_canonical_status", "not_reconciled")
        ent.setdefault("x_source_segment_type", "historical_text")
        if ent.get("mention_text") and ent.get("mention_id"):
            mention_by_text.setdefault(ent["mention_text"], ent["mention_id"])
    for idx, rel in enumerate(payload.get("relation_assertions", []), start=1):
        rel.setdefault("relation_id", f"R_{source_id}_{idx:04d}")
        rel.setdefault("source_id", source_id)
        if not rel.get("subject_mention_id"):
            subject_text = rel.get("subject_text") or rel.get("subject_mention_text")
            if subject_text in mention_by_text:
                rel["subject_mention_id"] = mention_by_text[subject_text]
        if not rel.get("object_mention_id"):
            object_text = rel.get("object_text") or rel.get("object_mention_text")
            if object_text in mention_by_text:
                rel["object_mention_id"] = mention_by_text[object_text]
        rel.setdefault("page_id", page_or_folio)
        rel.setdefault("page_start", page_start)
        rel.setdefault("page_end", page_end)
        rel.setdefault("qualifiers", {"certainty": rel.get("confidence", 0.0)})
        rel.setdefault("negation_flag", False)
        rel.setdefault("extraction_method", "LLM")
        rel.setdefault("extraction_tool", "stage_llm")
        rel.setdefault("extraction_tool_version", "prompt_minimal_v1.0")
        rel.setdefault("confidence", 0.0)
        rel.setdefault("created_at", created_at)
        rel.setdefault("creator_id", "llm")
        rel.setdefault("validation_status", "machine_only")
        rel.setdefault("note", None)


def set_stage_validation_status(payload: Dict[str, Any], stage: str) -> None:
    status = "machine_only" if stage == "stage1" else "machine_checked"
    validator = None if stage == "stage1" else f"{stage}_llm"
    for collection in ("entity_mentions", "relation_assertions"):
        for record in payload.get(collection, []):
            record["validation_status"] = status
            if validator:
                record["validator_id"] = validator


def normalize_raw_properties(ent: Dict[str, Any]) -> None:
    entity_type = ent.get("entity_type")
    raw = ent.get("raw_properties")
    if not isinstance(raw, dict):
        ent["raw_properties"] = {}
        return
    allowed = RAW_PROPERTY_KEYS.get(entity_type, set())
    aliases = RAW_PROPERTY_ALIASES.get(entity_type, {})
    normalized: Dict[str, Any] = {}
    for key, value in raw.items():
        target = aliases.get(key, key)
        if target in allowed or target.startswith("x_"):
            normalized[target] = value
        elif key in allowed:
            normalized[key] = value
        else:
            normalized[f"x_{key}"] = value
    ent["raw_properties"] = normalized


def repair_entity_offset(text: str, ent: Dict[str, Any]) -> None:
    mention = ent.get("mention_text")
    if not mention:
        return
    evidence = ent.get("evidence_text")
    if evidence:
        evidence_span = find_best_span(text, evidence, None) or find_flexible_span(text, evidence)
        if evidence_span:
            ent["evidence_text"] = text[evidence_span[0] : evidence_span[1]]
    span = find_best_span(text, mention, evidence)
    if span:
        ent["char_start"], ent["char_end"] = span


def repair_relation_offset(text: str, rel: Dict[str, Any]) -> None:
    evidence = rel.get("evidence_text")
    if not evidence:
        return
    span = find_best_span(text, evidence, None) or find_flexible_span(text, evidence)
    if span:
        rel["evidence_text"] = text[span[0] : span[1]]
        rel["char_start"], rel["char_end"] = span


def find_best_span(text: str, needle: str, evidence: Optional[str]) -> Optional[Tuple[int, int]]:
    if evidence:
        ev_start = text.find(evidence)
        if ev_start != -1:
            local = evidence.find(needle)
            if local != -1:
                start = ev_start + local
                return start, start + len(needle)
    start = text.find(needle)
    if start != -1:
        return start, start + len(needle)
    return None


def find_flexible_span(text: str, needle: str) -> Optional[Tuple[int, int]]:
    """Find a span while ignoring whitespace differences introduced by LLMs."""
    if not needle:
        return None
    compact_target = re.sub(r"\s+", "", needle)
    if not compact_target:
        return None
    compact_chars: List[str] = []
    index_map: List[int] = []
    for idx, ch in enumerate(text):
        if ch.isspace():
            continue
        compact_chars.append(ch)
        index_map.append(idx)
    compact_text = "".join(compact_chars)
    pos = compact_text.find(compact_target)
    if pos == -1:
        return None
    start = index_map[pos]
    end = index_map[pos + len(compact_target) - 1] + 1
    return start, end


def is_cjk(ch: str) -> bool:
    return "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"


def canonical_match_char(ch: str) -> str:
    return unicodedata.normalize("NFKC", ch)


def should_drop_space(prev_raw: Optional[str], next_raw: Optional[str]) -> bool:
    return bool(prev_raw and next_raw and is_cjk(prev_raw) and is_cjk(next_raw))


def should_drop_newline(prev_raw: Optional[str], next_raw: Optional[str]) -> bool:
    if not prev_raw or not next_raw:
        return False
    if prev_raw in "。！？!?；;：:":
        return False
    return is_cjk(prev_raw) and is_cjk(next_raw)


def compact_for_match(text: str) -> Tuple[str, List[int]]:
    chars: List[str] = []
    positions: List[int] = []
    ignored = set(",.;:!?\"'()[]{}《》〈〉（）【】、，。；：！？“”‘’·\n\r\t ")
    for idx, ch in enumerate(text):
        c = canonical_match_char(ch)
        if c.isspace() or c in ignored:
            continue
        chars.append(c)
        positions.append(idx)
    return "".join(chars), positions


def compact_equal(a: str, b: str) -> bool:
    return compact_for_match(a)[0] == compact_for_match(b)[0]


def build_offset_clean_text(raw: str) -> Tuple[str, List[int], Dict[str, int]]:
    chars: List[str] = []
    mapping: List[int] = []
    stats: Counter[str] = Counter()
    n = len(raw)
    for idx, ch in enumerate(raw):
        if ch in "\r\n":
            prev_raw = next((raw[j] for j in range(idx - 1, -1, -1) if raw[j] not in "\r\n\t "), None)
            next_raw = next((raw[j] for j in range(idx + 1, n) if raw[j] not in "\r\n\t "), None)
            if should_drop_newline(prev_raw, next_raw):
                stats["soft_newline_removed"] += 1
                continue
            if chars and chars[-1] != "\n":
                chars.append("\n")
                mapping.append(idx)
            continue
        if ch.isspace():
            prev_raw = next((raw[j] for j in range(idx - 1, -1, -1) if not raw[j].isspace()), None)
            next_raw = next((raw[j] for j in range(idx + 1, n) if not raw[j].isspace()), None)
            if should_drop_space(prev_raw, next_raw):
                stats["cjk_inner_space_removed"] += 1
                continue
            if chars and chars[-1] != " ":
                chars.append(" ")
                mapping.append(idx)
            continue
        chars.append(ch)
        mapping.append(idx)
    return "".join(chars), mapping, dict(stats)


def locate_in_clean(clean: str, target: str) -> Optional[Tuple[int, int, str]]:
    if not target:
        return None
    start = clean.find(target)
    if start != -1:
        method = "clean_exact_multiple_first" if clean.find(target, start + 1) != -1 else "clean_exact"
        return start, start + len(target), method
    haystack, hay_positions = compact_for_match(clean)
    needle, _positions = compact_for_match(target)
    if not needle:
        return None
    compact_start = haystack.find(needle)
    if compact_start == -1:
        return None
    method = "clean_compact_multiple_first" if haystack.find(needle, compact_start + 1) != -1 else "clean_compact"
    return hay_positions[compact_start], hay_positions[compact_start + len(needle) - 1] + 1, method


def clean_span_to_raw_span(clean_map: List[int], start: int, end: int) -> Optional[Tuple[int, int]]:
    if start < 0 or end <= start or end > len(clean_map):
        return None
    return clean_map[start], clean_map[end - 1] + 1


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_source_id(index: int) -> str:
    return f"MAZU_DA_0000_{index:04d}"


def extract_after(label: str, block: str) -> Optional[str]:
    m = re.search(rf"^{re.escape(label)}：(.*)$", block, flags=re.MULTILINE)
    return m.group(1).strip() if m else None


def split_editorial_note(content: str) -> Tuple[str, Optional[str]]:
    marker = "校記："
    if marker not in content:
        return content.strip(), None
    historical, editorial = content.split(marker, 1)
    return historical.strip(), editorial.strip()


@dataclass
class SourceDoc:
    index: int
    original_doc_id: str
    source_id: str
    title: str
    author: Optional[str]
    content_length_claim: Optional[int]
    historical_text: str
    editorial_note: Optional[str]
    raw_block_hash: str
    page_or_folio: Optional[str] = None
    page_start: Optional[int] = None
    page_end: Optional[int] = None


def parse_sources(raw_text: str) -> List[SourceDoc]:
    pattern = re.compile(
        r"=== 文献 (?P<index>\d+) ===\s*(?P<body>.*?)(?=\n=+\s*\n\s*=== 文献 \d+ ===|\Z)",
        flags=re.DOTALL,
    )
    docs: List[SourceDoc] = []
    for match in pattern.finditer(raw_text):
        index = int(match.group("index"))
        body = match.group("body").strip()
        original_doc_id = extract_after("编号", body) or f"mazu_DA_{index}"
        title = extract_after("标题", body) or f"文献 {index}"
        author = extract_after("作者", body)
        length_raw = extract_after("内容长度", body)
        content_length = None
        if length_raw:
            lm = re.search(r"\d+", length_raw)
            content_length = int(lm.group(0)) if lm else None
        page_or_folio = extract_after("页码", body)
        page_start = None
        page_end = None
        if page_or_folio:
            page_or_folio = page_or_folio.strip()
            page_numbers = re.findall(r"\d+", page_or_folio)
            if page_numbers:
                page_start = int(page_numbers[0])
                page_end = int(page_numbers[-1])
            else:
                page_or_folio = None
        cm = re.search(r"^内容：\s*(?P<content>.*)$", body, flags=re.DOTALL | re.MULTILINE)
        content = cm.group("content").strip() if cm else ""
        historical_text, editorial_note = split_editorial_note(content)
        docs.append(
            SourceDoc(
                index=index,
                original_doc_id=original_doc_id,
                source_id=make_source_id(index),
                title=title,
                author=author,
                content_length_claim=content_length,
                historical_text=historical_text,
                editorial_note=editorial_note,
                raw_block_hash=sha256_text(body),
                page_or_folio=page_or_folio,
                page_start=page_start,
                page_end=page_end,
            )
        )
    return docs


def source_record_public(doc: SourceDoc) -> Dict[str, Any]:
    return {
        "source_id": doc.source_id,
        "collection_name": "mazu_DA",
        "volume_name": infer_volume_name(doc.historical_text),
        "entry_no": f"{doc.index:04d}",
        "source_type": guess_source_type(doc.title, doc.historical_text),
        "title": doc.title,
        "page_id": doc.page_or_folio,
        "page_start": doc.page_start,
        "page_end": doc.page_end,
        "image_uri": None,
        "transcribed_text": "[not redistributed in public release; see x_released_text_scope]",
        "normalized_text": None,
        "language": "lzh",
        "script_type": "Mixed",
        "editorial_note": None,
        "rights_statement": "Public release contains structured annotations and short evidence snippets only; full text redistribution requires rights review.",
        "created_at": utc_now(),
        "updated_at": utc_now(),
        "creator_id": "pipeline",
        "validator_id": None,
        "validation_status": "machine_checked",
        "note": "Full transcribed text is retained only in internal per-source files unless rights are confirmed.",
        "x_original_doc_id": doc.original_doc_id,
        "x_author_or_compiler": doc.author,
        "x_content_length_claim": doc.content_length_claim,
        "x_historical_text_sha256": sha256_text(doc.historical_text),
        "x_has_editorial_note": doc.editorial_note is not None,
        "x_rights_status": "review_required",
        "x_redistribution_allowed": False,
        "x_released_text_scope": "structured_data_and_short_evidence_only",
        "x_source_access_mode": "compiled_text_file",
        "x_bibliography_id": f"BIB_MAZU_DA_{doc.index:04d}",
    }


def infer_volume_name(text: str) -> str:
    vols = re.findall(r"^卷[^\n：:]{0,30}", text, flags=re.MULTILINE)
    if not vols:
        return "unknown"
    unique: List[str] = []
    for vol in vols:
        vol = vol.strip()
        if vol and vol not in unique:
            unique.append(vol)
    return "；".join(unique[:8])


def bibliography_record(doc: SourceDoc) -> Dict[str, Any]:
    citation = doc.editorial_note or ""
    return {
        "bibliography_id": f"BIB_MAZU_DA_{doc.index:04d}",
        "source_id": doc.source_id,
        "original_doc_id": doc.original_doc_id,
        "work_title": doc.title,
        "compiler_author": doc.author,
        "edition_or_source_note": citation,
        "source_url": None,
        "doi": None,
        "isbn": None,
        "repository_or_database": None,
        "source_access_mode": "compiled_text_file",
        "rights_status": "review_required",
        "citation": citation,
    }


def internal_per_source_payload(doc: SourceDoc) -> Dict[str, Any]:
    # Build the extraction/validation text from the same text shown to the LLM.
    # Human review showed many valid entities/relations appear only in titles; if
    # the title is not part of transcribed_text, evidence copied from the title
    # cannot be located by the validator. Keep the historical body separately in
    # x_historical_text_raw while transcribed_text becomes the full extraction text.
    parts = []
    if doc.title:
        parts.append(f"【标题】\n{doc.title}")
    if doc.historical_text:
        parts.append(f"【正文】\n{doc.historical_text}")
    if doc.editorial_note:
        parts.append(f"【校記】\n校記：{doc.editorial_note}")
    full_text = "\n\n".join(parts)
    return {
        "source_record": {
            **source_record_public(doc),
            "transcribed_text": full_text,
            "editorial_note": doc.editorial_note,
            "x_historical_text_raw": doc.historical_text,
            "x_extraction_text_includes_title": True,
            "x_raw_block_sha256": doc.raw_block_hash,
        },
        "entity_mentions": [],
        "relation_assertions": [],
        "canonical_entities": [],
        "canonical_links": [],
    }


def load_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def build_stage_messages(prompt: str, source_payload: Dict[str, Any]) -> List[Dict[str, str]]:
    source = source_payload["source_record"]
    prompt = append_schema_contract_to_prompt(prompt, source.get("source_type"))
    metadata = {
        "source_id": source["source_id"],
        "original_doc_id": source.get("x_original_doc_id"),
        "title": source.get("title"),
        "author_or_compiler": source.get("x_author_or_compiler"),
        "source_type": source.get("source_type"),
        "language": source.get("language"),
        "script_type": source.get("script_type"),
        "has_editorial_note": bool(source.get("editorial_note")),
    }
    user = (
        "SOURCE_METADATA_JSON:\n"
        f"{json.dumps(metadata, ensure_ascii=False, indent=2)}\n\n"
        "EXTRACTION_TEXT_BEGIN\n"
        f"{source['transcribed_text']}\n"
        "EXTRACTION_TEXT_END\n"
    )
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": user},
    ]


def estimate_tokens(text: str, cjk_chars_per_token: float = 1.0, ascii_chars_per_token: float = 4.0) -> int:
    cjk = 0
    ascii_count = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf" or "\uf900" <= ch <= "\ufaff":
            cjk += 1
        elif code < 128:
            ascii_count += 1
        else:
            other += 1
    return int(cjk / cjk_chars_per_token + ascii_count / ascii_chars_per_token + other) + 1


def long_text_budget_for_source(source_id: str, config_path: Optional[str] = None) -> Dict[str, Any]:
    config = load_config(config_path)
    stage1 = stage_config(config, "stage1")
    token_cfg = config.get("token_estimation", {})
    per_path = PER_SOURCE_DIR / f"{source_id}.json"
    if not per_path.exists():
        raise SystemExit(f"Source file not found: {per_path}")
    payload = read_json(per_path)
    text = payload["source_record"]["transcribed_text"]
    prompt_path = Path(stage1.get("prompt") or default_prompt_for_stage("stage1"))
    if not prompt_path.is_absolute():
        prompt_path = ROOT / prompt_path
    prompt = load_prompt(prompt_path)
    request_preview = json.dumps(build_stage_messages(prompt, payload), ensure_ascii=False)
    cjk_ratio = float(token_cfg.get("cjk_chars_per_token", 1.0))
    ascii_ratio = float(token_cfg.get("ascii_chars_per_token", 4.0))
    context_window = int(stage1.get("context_window_tokens", 128000))
    max_input = int(stage1.get("max_input_tokens", context_window))
    max_output = int(stage1.get("max_output_tokens", 12288))
    safety_ratio = float(token_cfg.get("context_safety_ratio", 0.75))
    request_tokens = estimate_tokens(request_preview, cjk_ratio, ascii_ratio)
    source_tokens = estimate_tokens(text, cjk_ratio, ascii_ratio)
    policy = stage1.get("long_text_policy", {})
    fits_input_window = request_tokens <= int(max_input * safety_ratio)
    target_chunk_tokens = int(policy.get("target_input_tokens_per_chunk", max(1000, int(max_input * safety_ratio))))
    recommended_chunk_chars = None if fits_input_window else min(len(text), max(500, target_chunk_tokens))
    return {
        "source_id": source_id,
        "source_chars": len(text),
        "estimated_source_tokens": source_tokens,
        "estimated_stage1_request_tokens": request_tokens,
        "model": stage1.get("model"),
        "context_window_tokens": context_window,
        "max_input_tokens": max_input,
        "max_output_tokens": max_output,
        "fits_input_window": fits_input_window,
        "input_budget_used_ratio": round(request_tokens / max_input, 4) if max_input else None,
        "long_text_policy": policy,
        "recommended_strategy": (
            "single_source_complete_extraction; do not chunk by length; if output reaches max_output, switch to a higher-output model or schema-sliced complete extraction"
            if fits_input_window
            else "must_chunk_for_input_context"
        ),
        "recommended_chunk_chars": recommended_chunk_chars,
        "expected_chunk_count": (
            1 if fits_input_window else max(1, (len(text) + recommended_chunk_chars - 1) // recommended_chunk_chars)
        ),
    }


def build_stage_review_messages(
    prompt: str,
    source_payload: Dict[str, Any],
    stage: str,
    validation_errors: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, str]]:
    source = source_payload["source_record"]
    prompt = append_schema_contract_to_prompt(prompt, source.get("source_type"))
    task = "review_stage1_extraction" if stage == "stage2" else "adjudicate_remaining_issues"
    source_meta = {
            "source_id": source["source_id"],
            "original_doc_id": source.get("x_original_doc_id"),
            "title": source.get("title"),
            "author_or_compiler": source.get("x_author_or_compiler"),
            "source_type": source.get("source_type"),
            "language": source.get("language"),
            "script_type": source.get("script_type"),
            "has_editorial_note": bool(source.get("editorial_note")),
    }
    current_json = {
        "source_id": source["source_id"],
        "entity_mentions": source_payload.get("entity_mentions", []),
        "relation_assertions": source_payload.get("relation_assertions", []),
    }
    validation_report = {
        "error_count": len(validation_errors or []),
        "errors": validation_errors or [],
    }
    patch_schema = {
        "source_id": source["source_id"],
        "patch_stage": stage,
        "review_summary": "一句话概述本轮审核重点",
        "patch_operations": [
            {
                "op": "add_entity | update_entity | delete_entity | add_relation | update_relation | delete_relation",
                "target_id": "mention_id 或 relation_id；add 操作可为 null",
                "entity": "add_entity 时填写最小实体对象",
                "relation": "add_relation 时填写最小关系对象",
                "fields": "update 操作时填写需要修改的字段对象",
                "error_type": "对应程序错误类型或 llm_review",
                "reason": "为什么需要该操作",
                "evidence_text": "必须逐字来自完整输入文本；若删除无证据记录可为 null",
            }
        ],
    }
    user = (
        f"TASK: {task}\n\n"
        "SOURCE_METADATA_JSON:\n"
        f"{json.dumps(source_meta, ensure_ascii=False, indent=2)}\n\n"
        "EXTRACTION_TEXT_BEGIN\n"
        f"{source['transcribed_text']}\n"
        "EXTRACTION_TEXT_END\n\n"
        "CURRENT_JSON_BEGIN\n"
        f"{json.dumps(current_json, ensure_ascii=False, indent=2)}\n"
        "CURRENT_JSON_END\n\n"
        "VALIDATION_REPORT_JSON:\n"
        f"{json.dumps(validation_report, ensure_ascii=False, indent=2)}\n"
        "\nPATCH_OUTPUT_SCHEMA_JSON:\n"
        f"{json.dumps(patch_schema, ensure_ascii=False, indent=2)}\n"
    )
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": user},
    ]


def messages_for_stage(
    prompt: str,
    source_payload: Dict[str, Any],
    stage: str,
    validation_errors: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, str]]:
    if stage == "stage1":
        return build_stage_messages(prompt, source_payload)
    return build_stage_review_messages(prompt, source_payload, stage, validation_errors)


def call_chat_completions(
    messages: List[Dict[str, str]],
    model: str,
    api_key: str,
    base_url: str,
    temperature: float = 0,
    top_p: float = 1,
    timeout: int = 120,
    max_retries: int = 3,
    retry_sleep: float = 10,
    max_tokens: Optional[int] = None,
    max_completion_tokens: Optional[int] = None,
    heartbeat_interval: int = 30,
    provider: str = "deepseek",
    extra_body: Optional[Dict[str, Any]] = None,
    stream: bool = True,
    partial_output_path: Optional[Path] = None,
) -> str:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "top_p": top_p,
        "response_format": {"type": "json_object"},
    }
    if extra_body:
        body.update(extra_body)
    if max_tokens:
        body["max_tokens"] = max_tokens
    if max_completion_tokens:
        body["max_completion_tokens"] = max_completion_tokens
    if stream:
        body["stream"] = True
    data = None
    output_text = ""
    for attempt in range(max_retries + 1):
        started = time.time()
        request_id = hashlib.sha1(
            f"{model}:{started}:{attempt}:{len(json.dumps(messages, ensure_ascii=False))}".encode("utf-8")
        ).hexdigest()[:12]
        start_event = {
            "event": "remote_request_started",
            "request_id": request_id,
            "provider": provider,
            "model": model,
            "endpoint": endpoint,
            "attempt": attempt + 1,
            "timeout_seconds": timeout,
            "max_retries": max_retries,
            "request_max_tokens": max_tokens,
            "request_max_completion_tokens": max_completion_tokens,
            "stream": stream,
            "created_at": utc_now(),
        }
        append_monitor_event(start_event)
        print_monitor_event(start_event)
        stop_heartbeat = threading.Event()

        def heartbeat() -> None:
            while not stop_heartbeat.wait(max(1, heartbeat_interval)):
                elapsed = round(time.time() - started, 3)
                event = {
                    "event": "remote_request_waiting",
                    "request_id": request_id,
                    "provider": provider,
                    "model": model,
                    "attempt": attempt + 1,
                    "elapsed_seconds": elapsed,
                    "timeout_seconds": timeout,
                    "created_at": utc_now(),
                }
                append_monitor_event(event)
                print_monitor_event(event)

        heartbeat_thread: Optional[threading.Thread] = None
        if heartbeat_interval > 0:
            heartbeat_thread = threading.Thread(target=heartbeat, daemon=True)
            heartbeat_thread.start()
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if stream:
                    chunks: List[str] = []
                    finish_reason: Optional[str] = None
                    usage: Optional[Dict[str, Any]] = None
                    last_progress = time.time()
                    if partial_output_path:
                        partial_output_path.parent.mkdir(parents=True, exist_ok=True)
                        partial_output_path.write_text("", encoding="utf-8")
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        payload_text = line[5:].strip()
                        if payload_text == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload_text)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            usage = chunk.get("usage")
                        choices = chunk.get("choices") or []
                        if choices and isinstance(choices[0], dict):
                            choice = choices[0]
                            if choice.get("finish_reason") is not None:
                                finish_reason = str(choice.get("finish_reason"))
                            delta = choice.get("delta") or {}
                            content = delta.get("content")
                            if content:
                                text_piece = str(content)
                                chunks.append(text_piece)
                                if partial_output_path:
                                    with partial_output_path.open("a", encoding="utf-8", newline="") as f:
                                        f.write(text_piece)
                        if time.time() - last_progress >= max(1, heartbeat_interval):
                            progress_event = {
                                "event": "remote_stream_progress",
                                "request_id": request_id,
                                "provider": provider,
                                "model": model,
                                "attempt": attempt + 1,
                                "elapsed_seconds": round(time.time() - started, 3),
                                "received_chars": sum(len(part) for part in chunks),
                                "created_at": utc_now(),
                            }
                            append_monitor_event(progress_event)
                            print_monitor_event(progress_event)
                            last_progress = time.time()
                    output_text = "".join(chunks)
                    data = {"choices": [{"message": {"content": output_text}, "finish_reason": finish_reason}], "usage": usage}
                else:
                    raw_response = resp.read().decode("utf-8", errors="replace")
                    try:
                        data = json.loads(raw_response)
                    except json.JSONDecodeError as exc:
                        append_request_attempt(
                            {
                                "provider": provider,
                                "model": model,
                                "endpoint": endpoint,
                                "attempt": attempt + 1,
                                "status": "non_json_response",
                                "response_prefix": raw_response[:300],
                                "elapsed_seconds": round(time.time() - started, 3),
                                "created_at": utc_now(),
                            }
                        )
                        stop_heartbeat.set()
                        raise RemoteLLMError(
                            f"{provider} API returned non-JSON response: {raw_response[:300]}",
                            provider=provider,
                            retryable=False,
                        ) from exc
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=1)
            append_request_attempt(
                {
                    "provider": provider,
                    "model": model,
                    "endpoint": endpoint,
                    "attempt": attempt + 1,
                    "status": "ok",
                    "finish_reason": extract_finish_reason(data),
                    "usage": data.get("usage"),
                    "request_max_tokens": max_tokens,
                    "request_max_completion_tokens": max_completion_tokens,
                    "response_format": body.get("response_format"),
                    "stream": stream,
                    "received_chars": len(output_text) if stream else None,
                    "elapsed_seconds": round(time.time() - started, 3),
                    "created_at": utc_now(),
                }
            )
            finish_event = {
                "event": "remote_request_finished",
                "request_id": request_id,
                "provider": provider,
                "model": model,
                "attempt": attempt + 1,
                "finish_reason": extract_finish_reason(data),
                "usage": data.get("usage"),
                "received_chars": len(output_text) if stream else None,
                "elapsed_seconds": round(time.time() - started, 3),
                "created_at": utc_now(),
            }
            append_monitor_event(finish_event)
            print_monitor_event(finish_event)
            break
        except urllib.error.HTTPError as exc:
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=1)
            details = exc.read().decode("utf-8", errors="replace")
            error_code = extract_remote_error_code(details)
            quota_exhausted = is_quota_error(exc.code, error_code, details)
            retryable = exc.code in {429, 500, 502, 503, 504} and not quota_exhausted
            append_request_attempt(
                {
                    "provider": provider,
                    "model": model,
                    "endpoint": endpoint,
                    "attempt": attempt + 1,
                    "status": "http_error",
                    "http_status": exc.code,
                    "remote_error_code": error_code,
                    "retryable": retryable,
                    "quota_exhausted": quota_exhausted,
                    "elapsed_seconds": round(time.time() - started, 3),
                    "created_at": utc_now(),
                }
            )
            fail_event = {
                "event": "remote_request_failed",
                "request_id": request_id,
                "provider": provider,
                "model": model,
                "attempt": attempt + 1,
                "status": "http_error",
                "http_status": exc.code,
                "remote_error_code": error_code,
                "retryable": retryable,
                "quota_exhausted": quota_exhausted,
                "elapsed_seconds": round(time.time() - started, 3),
                "created_at": utc_now(),
            }
            append_monitor_event(fail_event)
            print_monitor_event(fail_event)
            if retryable and attempt < max_retries:
                time.sleep(retry_sleep * (attempt + 1))
                continue
            raise RemoteLLMError(
                f"{provider} API error {exc.code}: {details}",
                status_code=exc.code,
                error_code=error_code,
                retryable=retryable,
                quota_exhausted=quota_exhausted,
            ) from exc
        except (TimeoutError, socket.timeout, urllib.error.URLError, http.client.RemoteDisconnected, OSError) as exc:
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=1)
            retryable = True
            error_message = repr(exc)
            append_request_attempt(
                {
                    "provider": provider,
                    "model": model,
                    "endpoint": endpoint,
                    "attempt": attempt + 1,
                    "status": type(exc).__name__,
                    "error_message": error_message,
                    "retryable": retryable,
                    "elapsed_seconds": round(time.time() - started, 3),
                    "created_at": utc_now(),
                }
            )
            fail_event = {
                "event": "remote_request_failed",
                "request_id": request_id,
                "provider": provider,
                "model": model,
                "attempt": attempt + 1,
                "status": type(exc).__name__,
                "error_message": error_message,
                "retryable": retryable,
                "elapsed_seconds": round(time.time() - started, 3),
                "created_at": utc_now(),
            }
            append_monitor_event(fail_event)
            print_monitor_event(fail_event)
            if attempt < max_retries:
                time.sleep(retry_sleep * (attempt + 1))
                continue
            raise RemoteLLMError(
                f"{provider} request failed after {attempt + 1} attempt(s): {type(exc).__name__}: {exc}",
                provider=provider,
                retryable=retryable,
            ) from exc
    if data is None:
        raise RemoteLLMError(f"{provider} API returned no data.", provider=provider, retryable=True)
    choices = data.get("choices") or []
    if choices:
        message = choices[0].get("message") or {}
        content = message.get("content")
        if content is not None:
            return str(content)
    if data.get("result"):
        return str(data["result"])
    raise RemoteLLMError(f"Unexpected {provider} response format: {data!r}", provider=provider, retryable=False)


def extract_finish_reason(data: Dict[str, Any]) -> Optional[str]:
    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        value = choices[0].get("finish_reason")
        if value is not None:
            return str(value)
    if data.get("finish_reason") is not None:
        return str(data.get("finish_reason"))
    return None


def extract_remote_error_code(details: str) -> Optional[str]:
    try:
        payload = json.loads(details)
    except json.JSONDecodeError:
        return None
    for key in ("code", "error_code", "type"):
        value = payload.get(key)
        if value is not None:
            return str(value)
    error = payload.get("error")
    if isinstance(error, dict):
        for key in ("code", "type"):
            value = error.get(key)
            if value is not None:
                return str(value)
    return None


def is_quota_error(status_code: int, error_code: Optional[str], details: str) -> bool:
    if status_code != 429:
        return False
    haystack = f"{error_code or ''} {details}".lower()
    quota_terms = ("quota", "limit", "insufficient", "exceed", "exceeded", "rate limit", "rpm", "tpm", "1200")
    return any(term in haystack for term in quota_terms)


def call_llm(messages: List[Dict[str, str]], cfg: Dict[str, Any]) -> str:
    provider = cfg.get("provider") or cfg.get("model_provider") or "deepseek"
    model = resolve_deepseek_model(cfg)
    if provider in {"deepseek", "deepseek_official", "openai", "qianfan"}:
        # Legacy provider names are accepted but routed to DeepSeek.
        provider = "deepseek"
        key_file = cfg.get("key_file") or str(DEFAULT_KEY_FILE)
        file_values = load_key_file(key_file)
        env_name = cfg.get("api_key_environment_variable", "DEEPSEEK_API_KEY")
        api_key = credential_value([env_name, "DEEPSEEK_API_KEY", "DEEPSEEK_KEY"], file_values)
        if not api_key:
            raise SystemExit(f"Missing DeepSeek API key. Set {env_name} or provide the first non-empty line in {key_file}.")
        extra_body: Dict[str, Any] = {}
        if cfg.get("disable_thinking", True):
            extra_body["thinking"] = {"type": "disabled"}
        return call_chat_completions(
            messages,
            model,
            api_key,
            base_url=str(cfg.get("base_url", "https://api.deepseek.com")),
            temperature=float(cfg.get("temperature", 0)),
            top_p=float(cfg.get("top_p", 1)),
            timeout=int(cfg.get("timeout", 120)),
            max_retries=int(cfg.get("max_retries", 3)),
            retry_sleep=float(cfg.get("retry_sleep", 10)),
            max_tokens=int(cfg.get("max_output_tokens", 12000)),
            max_completion_tokens=optional_positive_int(cfg.get("max_completion_tokens")),
            heartbeat_interval=int(cfg.get("heartbeat_interval", 30)),
            provider="deepseek",
            extra_body=extra_body,
            stream=bool(cfg.get("stream", True)),
            partial_output_path=Path(cfg["partial_output_path"]) if cfg.get("partial_output_path") else None,
        )
    raise SystemExit(f"Unsupported model provider: {provider}")


def validate_extraction_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    errors: List[Dict[str, Any]] = []
    source = payload.get("source_record", {})
    source_id = source.get("source_id")
    text = source.get("transcribed_text", "")
    mention_ids = set()
    mention_lookup: Dict[str, Dict[str, Any]] = {}
    entity_signatures: Dict[Tuple[str, str, str, str], int] = {}
    relation_signatures: Dict[Tuple[str, str, str, str], int] = {}

    for idx, ent in enumerate(payload.get("entity_mentions", []), start=1):
        mid = ent.get("mention_id")
        if not mid:
            errors.append(err("entity_missing_id", source_id, idx, "Entity mention has no mention_id."))
        elif mid in mention_ids:
            errors.append(err("duplicate_mention_id", source_id, idx, mid))
        else:
            mention_ids.add(mid)
            mention_lookup[mid] = ent
        if ent.get("entity_type") not in ENTITY_TYPES:
            errors.append(err("invalid_entity_type", source_id, idx, str(ent.get("entity_type"))))
        raw = ent.get("raw_properties")
        if isinstance(raw, dict):
            allowed = RAW_PROPERTY_KEYS.get(ent.get("entity_type"), set())
            invalid = [key for key in raw if key not in allowed and not key.startswith("x_")]
            if invalid:
                errors.append(err("invalid_raw_property", source_id, idx, ",".join(invalid)))
        check_span(errors, text, ent, source_id, idx, "entity")
        evidence = ent.get("evidence_text")
        if evidence and evidence not in text:
            errors.append(err("entity_evidence_not_found", source_id, idx, evidence[:120]))
        signature = entity_duplicate_signature(ent)
        if any(signature):
            previous_idx = entity_signatures.get(signature)
            if previous_idx is not None:
                errors.append(
                    err(
                        "duplicate_entity_signature",
                        source_id,
                        idx,
                        f"duplicates entity #{previous_idx}: {signature[0]} {signature[1]}",
                    )
                )
            else:
                entity_signatures[signature] = idx

    for idx, rel in enumerate(payload.get("relation_assertions", []), start=1):
        pred = rel.get("predicate")
        if pred not in RELATION_PREDICATES:
            errors.append(err("invalid_predicate", source_id, idx, str(pred)))
        subj = mention_lookup.get(rel.get("subject_mention_id"))
        obj = mention_lookup.get(rel.get("object_mention_id"))
        for field in ("subject_mention_id", "object_mention_id"):
            if rel.get(field) not in mention_ids:
                errors.append(err("broken_relation_reference", source_id, idx, f"{field}={rel.get(field)}"))
        if pred in RELATION_TYPE_RULES and subj and obj:
            subject_allowed, object_allowed = RELATION_TYPE_RULES[pred]
            if subj.get("entity_type") not in subject_allowed or obj.get("entity_type") not in object_allowed:
                errors.append(
                    err(
                        "relation_type_mismatch",
                        source_id,
                        idx,
                        f"{pred}: {subj.get('entity_type')} -> {obj.get('entity_type')}",
                    )
                )
        check_span(errors, text, rel, source_id, idx, "relation")
        evidence = rel.get("evidence_text")
        if evidence and evidence not in text:
            errors.append(err("relation_evidence_not_found", source_id, idx, evidence[:120]))
        signature = relation_duplicate_signature(rel)
        if any(signature):
            previous_idx = relation_signatures.get(signature)
            if previous_idx is not None:
                errors.append(
                    err(
                        "duplicate_relation_signature",
                        source_id,
                        idx,
                        f"duplicates relation #{previous_idx}: {signature[0]} {signature[1]}->{signature[2]}",
                    )
                )
            else:
                relation_signatures[signature] = idx
    return errors


def norm_signature_value(value: Any) -> str:
    return str(value or "").strip()


def entity_duplicate_signature(ent: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (
        norm_signature_value(ent.get("entity_type")),
        norm_signature_value(ent.get("mention_text")),
        norm_signature_value(ent.get("evidence_text")),
        norm_signature_value(ent.get("x_source_segment_type")),
    )


def relation_duplicate_signature(rel: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (
        norm_signature_value(rel.get("predicate")),
        norm_signature_value(rel.get("subject_mention_id") or rel.get("subject_text") or rel.get("subject_mention_text")),
        norm_signature_value(rel.get("object_mention_id") or rel.get("object_text") or rel.get("object_mention_text")),
        norm_signature_value(rel.get("evidence_text")),
    )


def check_span(
    errors: List[Dict[str, Any]],
    text: str,
    record: Dict[str, Any],
    source_id: Optional[str],
    idx: int,
    kind: str,
) -> None:
    start = record.get("char_start")
    end = record.get("char_end")
    if start is None or end is None:
        errors.append(err(f"{kind}_missing_offset", source_id, idx, "char_start/char_end missing"))
        return
    if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start or end > len(text):
        errors.append(err(f"{kind}_invalid_offset", source_id, idx, f"{start}:{end}"))
        return
    mention_text = record.get("mention_text")
    evidence_text = record.get("evidence_text")
    span = text[start:end]
    if mention_text and span != mention_text and mention_text not in span:
        errors.append(err(f"{kind}_offset_mismatch", source_id, idx, f"span={span[:80]} mention={mention_text}"))
    if not mention_text and evidence_text and span != evidence_text and evidence_text not in span:
        errors.append(err(f"{kind}_evidence_offset_mismatch", source_id, idx, f"span={span[:80]} evidence={evidence_text[:80]}"))


def err(code: str, source_id: Optional[str], index: int, message: str) -> Dict[str, Any]:
    return {"code": code, "source_id": source_id, "index": index, "message": message}


def cmd_split_sources(args: argparse.Namespace) -> None:
    raw_path = Path(args.input)
    raw = read_text(raw_path)
    docs = parse_sources(raw)
    if not docs:
        raise SystemExit(f"No source documents parsed from {raw_path}")
    PER_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    public_sources = []
    bibliography = []
    for doc in docs:
        payload = internal_per_source_payload(doc)
        write_json(PER_SOURCE_DIR / f"{doc.source_id}.json", payload)
        public_sources.append(source_record_public(doc))
        bibliography.append(bibliography_record(doc))
    write_jsonl(GLOBAL_DIR / "source_records_public.jsonl", public_sources)
    write_jsonl(GLOBAL_DIR / "source_bibliography.jsonl", bibliography)
    manifest = {
        "created_at": utc_now(),
        "input_file": str(raw_path),
        "input_sha256": sha256_file(raw_path),
        "source_count": len(docs),
        "source_id_first": docs[0].source_id,
        "source_id_last": docs[-1].source_id,
        "public_source_records": str(GLOBAL_DIR / "source_records_public.jsonl"),
        "source_bibliography": str(GLOBAL_DIR / "source_bibliography.jsonl"),
    }
    write_json(ROOT / "reports" / "split_manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def cmd_prepare_requests(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    cfg = stage_config(config, args.stage)
    prompt_path = Path(args.prompt) if args.prompt else default_prompt_for_stage(args.stage)
    prompt = load_prompt(prompt_path)
    out_dir = ROOT / "reports" / "llm_requests" / args.stage
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    paths = sorted(PER_SOURCE_DIR.glob("MAZU_DA_*.json"))
    if args.source_id:
        paths = [PER_SOURCE_DIR / f"{args.source_id}.json"]
    for path in paths:
        if not path.exists():
            raise SystemExit(f"Source file not found: {path}")
        payload = read_json(path)
        errors = validate_extraction_payload(payload) if args.stage != "stage1" else []
        messages = messages_for_stage(prompt, payload, args.stage, errors)
        request_payload = {
            "provider": cfg.get("provider") or cfg.get("model_provider"),
            "model": args.model or cfg.get("model"),
            "messages": messages,
            "source_id": payload["source_record"]["source_id"],
            "prompt": str(prompt_path),
            "created_at": utc_now(),
        }
        write_json(out_dir / f"{payload['source_record']['source_id']}.request.json", request_payload)
        count += 1
        if args.limit and count >= args.limit:
            break
    print(f"Prepared {count} request payloads in {out_dir}")


def cmd_run_llm(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    cfg = stage_config(config, args.stage)
    if args.model:
        cfg["model"] = args.model
    prompt_path = Path(args.prompt) if args.prompt else default_prompt_for_stage(args.stage)
    prompt = load_prompt(prompt_path)
    source_paths = sorted(PER_SOURCE_DIR.glob("MAZU_DA_*.json"))
    if args.source_id:
        source_paths = [PER_SOURCE_DIR / f"{args.source_id}.json"]
    if args.limit:
        source_paths = source_paths[: args.limit]
    output_dir = ROOT / "reports" / "llm_outputs" / args.stage
    output_dir.mkdir(parents=True, exist_ok=True)
    for path in source_paths:
        if not path.exists():
            raise SystemExit(f"Source file not found: {path}")
        payload = read_json(path)
        source_id = payload["source_record"]["source_id"]
        errors = validate_extraction_payload(payload) if args.stage != "stage1" else []
        messages = messages_for_stage(prompt, payload, args.stage, errors)
        cfg["timeout"] = args.timeout
        partial_path = output_dir / f"{source_id}.raw.partial.txt"
        cfg["partial_output_path"] = str(partial_path)
        text = call_llm(messages, cfg)
        raw_path = output_dir / f"{source_id}.raw.txt"
        raw_path.write_text(text, encoding="utf-8")
        if partial_path.exists():
            partial_path.unlink()
        parsed = parse_llm_json(text)
        write_json(output_dir / f"{source_id}.json", parsed)
        time.sleep(args.sleep)
        print(f"Wrote {source_id}")


def cmd_import_llm_outputs(args: argparse.Namespace) -> None:
    input_dir = Path(args.input_dir)
    updated = 0
    auto_repair_enabled = not getattr(args, "skip_auto_repair", False)
    for out_path in sorted(input_dir.glob("MAZU_DA_*.json")):
        source_id = out_path.stem
        per_path = PER_SOURCE_DIR / f"{source_id}.json"
        if not per_path.exists():
            print(f"Skip unknown source output: {out_path}")
            continue
        if args.stage == "stage1":
            payload = read_json(per_path)
            extracted = read_json(out_path)
            payload["entity_mentions"] = extracted.get("entity_mentions", [])
            payload["relation_assertions"] = extracted.get("relation_assertions", [])
            normalize_extraction_payload(payload)
            set_stage_validation_status(payload, args.stage)
            payload, repair_report = maybe_auto_repair_payload(
                payload,
                source_id,
                args.stage,
                enabled=auto_repair_enabled,
            )
            write_json(per_path, payload)
        else:
            previous = read_json(per_path)
            previous_errors = validate_extraction_payload(previous)
            patch = read_json(out_path)
            candidate, patch_report = apply_patch_payload(previous, patch, source_id, args.stage)
            candidate, repair_report = maybe_auto_repair_payload(
                candidate,
                source_id,
                args.stage,
                enabled=auto_repair_enabled,
            )
            candidate_errors = validate_extraction_payload(candidate)
            if len(candidate_errors) > len(previous_errors):
                write_json(
                    out_path.with_suffix(".rejected.json"),
                    {
                        "source_id": source_id,
                        "stage": args.stage,
                        "reason": "validation_error_count_worsened",
                        "previous_error_count": len(previous_errors),
                        "candidate_error_count": len(candidate_errors),
                        "patch_report": patch_report,
                        "auto_repair_report": repair_report,
                    },
                )
                print(f"Rejected {source_id} {args.stage}; see reports/stage_patches and reports/errors.")
                continue
            write_json(per_path, candidate)
        updated += 1
    print(f"Imported {updated} LLM output files into per-source payloads.")


def import_one_stage_output(source_id: str, stage: str) -> None:
    out_path = ROOT / "reports" / "llm_outputs" / stage / f"{source_id}.json"
    per_path = PER_SOURCE_DIR / f"{source_id}.json"
    if not out_path.exists():
        raise SystemExit(f"Missing LLM output: {out_path}")
    payload = read_json(per_path)
    extracted = read_json(out_path)
    if stage == "stage1":
        payload["entity_mentions"] = extracted.get("entity_mentions", [])
        payload["relation_assertions"] = extracted.get("relation_assertions", [])
        normalize_extraction_payload(payload)
        set_stage_validation_status(payload, stage)
        payload, _repair_report = maybe_auto_repair_payload(payload, source_id, stage)
        write_json(per_path, payload)
        return
    candidate, _report = apply_patch_payload(payload, extracted, source_id, stage)
    candidate, _repair_report = maybe_auto_repair_payload(candidate, source_id, stage)
    write_json(per_path, candidate)


def extraction_collections(payload: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    return payload.setdefault("entity_mentions", []), payload.setdefault("relation_assertions", [])


def next_entity_id(source_id: str, entities: List[Dict[str, Any]]) -> str:
    max_num = 0
    pattern = re.compile(rf"^EM_{re.escape(source_id)}_(\d+)$")
    for ent in entities:
        mid = str(ent.get("mention_id") or "")
        match = pattern.match(mid)
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"EM_{source_id}_{max_num + 1:04d}"


def next_relation_id(source_id: str, relations: List[Dict[str, Any]]) -> str:
    max_num = 0
    pattern = re.compile(rf"^R_{re.escape(source_id)}_(\d+)$")
    for rel in relations:
        rid = str(rel.get("relation_id") or "")
        match = pattern.match(rid)
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"R_{source_id}_{max_num + 1:04d}"


def normalized_lookup_key(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").strip())


def entity_lookup_tables(
    entities: List[Dict[str, Any]]
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    by_text: Dict[str, Dict[str, Any]] = {}
    for ent in entities:
        mid = ent.get("mention_id")
        if mid:
            by_id[str(mid)] = ent
        for key in ("mention_text", "normalized_mention_text"):
            text = ent.get(key)
            if not text:
                continue
            raw_key = str(text).strip()
            compact_key = normalized_lookup_key(text)
            if raw_key:
                by_text.setdefault(raw_key, ent)
            if compact_key:
                by_text.setdefault(compact_key, ent)
    return by_id, by_text


def relation_endpoint_text(rel: Dict[str, Any], side: str) -> Optional[str]:
    return rel.get(f"{side}_text") or rel.get(f"{side}_mention_text")


def find_relation_endpoint(
    rel: Dict[str, Any],
    side: str,
    mention_by_id: Dict[str, Dict[str, Any]],
    mention_by_text: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    mid = rel.get(f"{side}_mention_id")
    if mid and str(mid) in mention_by_id:
        return mention_by_id[str(mid)]
    text = relation_endpoint_text(rel, side)
    if text:
        return mention_by_text.get(str(text).strip()) or mention_by_text.get(normalized_lookup_key(text))
    return None


def sync_relation_endpoint(rel: Dict[str, Any], side: str, ent: Optional[Dict[str, Any]]) -> None:
    if not ent:
        return
    rel[f"{side}_mention_id"] = ent.get("mention_id")
    rel[f"{side}_text"] = ent.get("mention_text")
    rel[f"{side}_mention_text"] = ent.get("mention_text")


def link_relation_endpoints(
    rel: Dict[str, Any],
    mention_by_id: Dict[str, Dict[str, Any]],
    mention_by_text: Dict[str, Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    subj = find_relation_endpoint(rel, "subject", mention_by_id, mention_by_text)
    obj = find_relation_endpoint(rel, "object", mention_by_id, mention_by_text)
    sync_relation_endpoint(rel, "subject", subj)
    sync_relation_endpoint(rel, "object", obj)
    return subj, obj


def relation_types_valid(predicate: Any, subj: Optional[Dict[str, Any]], obj: Optional[Dict[str, Any]]) -> bool:
    if predicate not in RELATION_TYPE_RULES or not subj or not obj:
        return False
    subject_allowed, object_allowed = RELATION_TYPE_RULES[str(predicate)]
    return subj.get("entity_type") in subject_allowed and obj.get("entity_type") in object_allowed


def ensure_relation_type_alignment(
    rel: Dict[str, Any],
    subj: Optional[Dict[str, Any]],
    obj: Optional[Dict[str, Any]],
    candidate: Dict[str, Any],
    source_id: str,
    reason: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str]]:
    if not subj or not obj or rel.get("predicate") not in RELATION_TYPE_RULES:
        return subj, obj, None
    if relation_types_valid(rel.get("predicate"), subj, obj):
        return subj, obj, None
    predicate = rel.get("predicate")
    if predicate in {"Commissioned_By", "Sponsored_By", "Authored_By"} and relation_types_valid(predicate, obj, subj):
        reverse_relation_endpoints(rel)
        return obj, subj, "reverse_relation"
    if predicate == "Participated_In" and obj.get("entity_type") != "Event" and subj.get("entity_type") == "Event":
        reverse_relation_endpoints(rel)
        return obj, subj, "reverse_relation"
    return subj, obj, None


def reverse_relation_endpoints(rel: Dict[str, Any]) -> None:
    for suffix in ("mention_id", "text", "mention_text"):
        left = f"subject_{suffix}"
        right = f"object_{suffix}"
        rel[left], rel[right] = rel.get(right), rel.get(left)


def coerce_invalid_predicate(
    rel: Dict[str, Any],
    subj: Optional[Dict[str, Any]],
    obj: Optional[Dict[str, Any]],
    source_type: Optional[str] = None,
) -> Optional[str]:
    old_pred = rel.get("predicate")
    if old_pred in RELATION_PREDICATES:
        return None
    subj_type = subj.get("entity_type") if subj else None
    obj_type = obj.get("entity_type") if obj else None
    new_pred: Optional[str] = None
    if source_type in PLAQUE_COUPLET_SOURCE_TYPES and old_pred in AUTHORSHIP_PREDICATE_ALIASES:
        if subj_type in {"Person", "Organization"} and obj_type == "Artifact":
            rel["predicate"] = "Authored_By"
            reverse_relation_endpoints(rel)
            return str(old_pred)
        if subj_type == "Artifact" and obj_type in {"Person", "Organization"}:
            new_pred = "Authored_By"
    elif source_type in PLAQUE_COUPLET_SOURCE_TYPES and old_pred in DONATION_PREDICATE_ALIASES:
        if subj_type in {"Person", "Organization"} and obj_type in {"Artifact", "Event"}:
            rel["predicate"] = "Sponsored_By"
            reverse_relation_endpoints(rel)
            return str(old_pred)
        if subj_type in {"Artifact", "Event"} and obj_type in {"Person", "Organization"}:
            new_pred = "Sponsored_By"
        elif subj_type in {"Artifact", "Event"} and obj_type in {"Deity", "Person"}:
            new_pred = "Dedicated_To"
    elif old_pred in {"Created", "Created_By"}:
        if subj_type in {"Person", "Organization"} and obj_type == "Artifact":
            rel["predicate"] = "Authored_By"
            reverse_relation_endpoints(rel)
            return str(old_pred)
        if subj_type == "Artifact" and obj_type in {"Person", "Organization"}:
            new_pred = "Authored_By"
    elif old_pred == "Held_By":
        new_pred = "Participated_In"
        if subj_type == "Event" and obj_type in {"Person", "Deity", "Organization"}:
            reverse_relation_endpoints(rel)
    elif old_pred == "Located_At":
        new_pred = "Occurred_At" if subj_type == "Event" else "Located_In"
    elif old_pred in INVALID_PREDICATE_REWRITE_RULES:
        new_pred = INVALID_PREDICATE_REWRITE_RULES[str(old_pred)]
    if new_pred:
        rel["predicate"] = new_pred
        return str(old_pred)
    return None


def relation_snapshot(rel: Dict[str, Any], reason: str) -> Dict[str, Any]:
    return {
        "relation_id": rel.get("relation_id"),
        "predicate": rel.get("predicate"),
        "subject_mention_id": rel.get("subject_mention_id"),
        "subject_text": rel.get("subject_text") or rel.get("subject_mention_text"),
        "object_mention_id": rel.get("object_mention_id"),
        "object_text": rel.get("object_text") or rel.get("object_mention_text"),
        "evidence_text": rel.get("evidence_text"),
        "confidence": rel.get("confidence"),
        "reason": reason,
        "recorded_at": utc_now(),
    }


def append_unique_snapshot(container: Dict[str, Any], key: str, snapshot: Dict[str, Any]) -> None:
    values = container.setdefault(key, [])
    if not isinstance(values, list):
        values = [values]
        container[key] = values
    signature = (
        snapshot.get("kind"),
        snapshot.get("mention_id"),
        snapshot.get("relation_id"),
        snapshot.get("predicate"),
        snapshot.get("subject_text"),
        snapshot.get("object_text"),
        snapshot.get("evidence_text"),
        snapshot.get("reason"),
    )
    for existing in values:
        if not isinstance(existing, dict):
            continue
        existing_signature = (
            existing.get("kind"),
            existing.get("mention_id"),
            existing.get("relation_id"),
            existing.get("predicate"),
            existing.get("subject_text"),
            existing.get("object_text"),
            existing.get("evidence_text"),
            existing.get("reason"),
        )
        if existing_signature == signature:
            return
    values.append(snapshot)


def preserve_unexpressed_relation(
    payload: Dict[str, Any],
    rel: Dict[str, Any],
    reason: str,
    mention_by_id: Dict[str, Dict[str, Any]],
) -> None:
    snapshot = relation_snapshot(rel, reason)
    subj = mention_by_id.get(str(rel.get("subject_mention_id") or ""))
    obj = mention_by_id.get(str(rel.get("object_mention_id") or ""))
    target = subj or obj
    if target:
        raw = target.setdefault("raw_properties", {})
        if not isinstance(raw, dict):
            raw = {}
            target["raw_properties"] = raw
        append_unique_snapshot(raw, "x_unexpressed_relations", snapshot)
        object_text = snapshot.get("object_text")
        if target.get("entity_type") == "Event" and object_text and rel.get("predicate") in {
            "Occurred_At",
            "Held_At",
            "Located_At",
            "Occurred_At_Artifact",
        }:
            if not raw.get("location_expression_raw"):
                raw["location_expression_raw"] = object_text
            else:
                append_unique_snapshot(
                    raw,
                    "x_location_expression_raw_candidates",
                    {"object_text": object_text, "reason": reason, "recorded_at": utc_now()},
                )
    else:
        source = payload.setdefault("source_record", {})
        append_unique_snapshot(source, "x_auto_repair_unlinked_relations", snapshot)


def quarantine_snapshot(kind: str, record: Dict[str, Any], reason: str) -> Dict[str, Any]:
    keys = (
        ("mention_id", "entity_type", "mention_text", "evidence_text")
        if kind == "entity"
        else (
            "relation_id",
            "predicate",
            "subject_mention_id",
            "subject_text",
            "object_mention_id",
            "object_text",
            "evidence_text",
        )
    )
    snapshot = {key: record.get(key) for key in keys}
    snapshot.update({"kind": kind, "reason": reason, "recorded_at": utc_now()})
    return snapshot


def quarantine_record(payload: Dict[str, Any], kind: str, record: Dict[str, Any], reason: str) -> None:
    source = payload.setdefault("source_record", {})
    append_unique_snapshot(source, "x_auto_repair_quarantined_records", quarantine_snapshot(kind, record, reason))


def entity_has_valid_offset(text: str, ent: Dict[str, Any]) -> bool:
    start = ent.get("char_start")
    end = ent.get("char_end")
    mention = ent.get("mention_text")
    if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start or end > len(text):
        return False
    span = text[start:end]
    return not mention or span == mention or mention in span


def relation_has_valid_evidence(text: str, rel: Dict[str, Any]) -> bool:
    evidence = rel.get("evidence_text")
    if evidence and evidence not in text:
        return False
    start = rel.get("char_start")
    end = rel.get("char_end")
    if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start or end > len(text):
        return False
    if evidence and text[start:end] != evidence and evidence not in text[start:end]:
        return False
    return True


def repair_relation_evidence(
    text: str,
    rel: Dict[str, Any],
    subj: Optional[Dict[str, Any]],
    obj: Optional[Dict[str, Any]],
) -> bool:
    evidence = rel.get("evidence_text")
    if evidence and evidence in text:
        repair_relation_offset(text, rel)
        return False
    if evidence:
        span = find_flexible_span(text, evidence)
        if span:
            rel["evidence_text"] = text[span[0] : span[1]]
            rel["char_start"], rel["char_end"] = span
            return True
    starts: List[int] = []
    ends: List[int] = []
    for ent in (subj, obj):
        if not ent:
            continue
        start = ent.get("char_start")
        end = ent.get("char_end")
        if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= len(text):
            starts.append(start)
            ends.append(end)
    if starts and ends:
        start = min(starts)
        end = max(ends)
        if 0 <= start < end <= len(text) and end - start <= 500:
            rel["evidence_text"] = text[start:end]
            rel["char_start"], rel["char_end"] = start, end
            return True
    return False


def repair_entity_evidence(text: str, ent: Dict[str, Any]) -> bool:
    evidence = ent.get("evidence_text")
    if evidence and evidence in text:
        repair_entity_offset(text, ent)
        return False
    if evidence:
        span = find_flexible_span(text, evidence)
        if span:
            ent["evidence_text"] = text[span[0] : span[1]]
            repair_entity_offset(text, ent)
            return True
    mention = ent.get("mention_text")
    if mention and mention in text:
        ent["evidence_text"] = mention
        repair_entity_offset(text, ent)
        return True
    return False


def best_entity_anchor_from_evidence(text: str, ent: Dict[str, Any]) -> Optional[Tuple[int, int, str]]:
    evidence = ent.get("evidence_text")
    if not evidence:
        return None
    span = find_best_span(text, evidence, None) or find_flexible_span(text, evidence)
    if span:
        return span[0], span[1], "evidence_text"
    raw = ent.get("raw_properties")
    if isinstance(raw, dict):
        for key in ("name_raw", "title_raw", "raw_text", "event_type_raw", "location_expression_raw"):
            value = raw.get(key)
            if isinstance(value, str) and value:
                value_span = find_best_span(text, value, None) or find_flexible_span(text, value)
                if value_span:
                    return value_span[0], value_span[1], key
    return None


def repair_unlocated_entity_to_anchor(text: str, ent: Dict[str, Any]) -> bool:
    if entity_has_valid_offset(text, ent):
        return False
    anchor = best_entity_anchor_from_evidence(text, ent)
    if not anchor:
        return False
    start, end, source_key = anchor
    old_mention = ent.get("mention_text")
    old_evidence = ent.get("evidence_text")
    raw_slice = text[start:end]
    raw = ent.setdefault("raw_properties", {})
    if not isinstance(raw, dict):
        raw = {}
        ent["raw_properties"] = raw
    raw.setdefault("x_model_mention_text", old_mention)
    raw.setdefault("x_model_evidence_text", old_evidence)
    raw.setdefault("x_anchor_source_key", source_key)
    if ent.get("entity_type") == "Event":
        raw.setdefault("name_raw", old_mention)
    elif ent.get("entity_type") == "Artifact":
        raw.setdefault("title_raw", old_mention)
    elif ent.get("entity_type") in {"Person", "Deity", "Location", "Organization", "Concept"}:
        raw.setdefault("name_raw", old_mention)
    ent["mention_text"] = raw_slice
    ent["normalized_mention_text"] = raw_slice
    ent["evidence_text"] = raw_slice
    ent["char_start"], ent["char_end"] = start, end
    ent["x_offset_repair_method"] = "anchor_from_evidence_or_raw_property"
    return True


def clean_offset_repair_payload(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    candidate = json.loads(json.dumps(payload, ensure_ascii=False))
    source = candidate.get("source_record", {})
    source_id = source.get("source_id")
    raw_text = source.get("transcribed_text", "")
    clean_text, clean_map, clean_stats = build_offset_clean_text(raw_text)
    stats: Counter[str] = Counter(clean_stats)
    notes: List[Dict[str, Any]] = []
    source["x_clean_text_for_offset"] = clean_text
    source["x_clean_text_note"] = "Generated by mazu_pipeline.clean_offset_repair_payload; transcribed_text remains unchanged."

    def fix_entity(ent: Dict[str, Any], idx: int) -> None:
        evidence = ent.get("evidence_text") or ""
        mention = ent.get("mention_text") or ""
        evidence_span = locate_in_clean(clean_text, evidence) if evidence else None
        if evidence and evidence_span:
            raw_span = clean_span_to_raw_span(clean_map, evidence_span[0], evidence_span[1])
            if raw_span:
                raw_slice = raw_text[raw_span[0] : raw_span[1]]
                if raw_slice != evidence:
                    ent["x_original_evidence_text_before_clean_offset"] = evidence
                    ent["evidence_text"] = raw_slice
                    ent["x_evidence_repair_method"] = evidence_span[2]
                    stats["entity_evidence_repaired_from_clean"] += 1
        elif evidence:
            notes.append(
                {
                    "source_id": source_id,
                    "record_kind": "entity",
                    "index": idx,
                    "reason": "evidence_not_found_in_clean",
                    "text": evidence[:120],
                }
            )
        mention_span = locate_in_clean(clean_text, mention) if mention else None
        if mention_span:
            raw_span = clean_span_to_raw_span(clean_map, mention_span[0], mention_span[1])
            if raw_span:
                raw_slice = raw_text[raw_span[0] : raw_span[1]]
                if mention in raw_slice or raw_slice == mention:
                    ent["char_start"], ent["char_end"] = raw_span
                    ent["x_offset_repair_method"] = mention_span[2]
                    stats["entity_offset_repaired_from_clean"] += 1
                elif compact_equal(raw_slice, mention):
                    ent["x_original_mention_text_before_clean_offset"] = mention
                    ent["mention_text"] = raw_slice
                    ent["normalized_mention_text"] = raw_slice
                    ent["char_start"], ent["char_end"] = raw_span
                    ent["x_offset_repair_method"] = mention_span[2] + "_mention_restored_to_raw"
                    stats["entity_mention_restored_to_raw_from_clean"] += 1
                    stats["entity_offset_repaired_from_clean"] += 1
                else:
                    notes.append(
                        {
                            "source_id": source_id,
                            "record_kind": "entity",
                            "index": idx,
                            "reason": "mention_clean_match_not_raw_safe",
                            "mention": mention,
                            "raw_slice": raw_slice[:120],
                        }
                    )
        elif mention:
            notes.append(
                {
                    "source_id": source_id,
                    "record_kind": "entity",
                    "index": idx,
                    "reason": "mention_not_found_in_clean",
                    "text": mention[:120],
                }
            )

    def fix_relation(rel: Dict[str, Any], idx: int) -> None:
        evidence = rel.get("evidence_text") or ""
        evidence_span = locate_in_clean(clean_text, evidence) if evidence else None
        if evidence_span:
            raw_span = clean_span_to_raw_span(clean_map, evidence_span[0], evidence_span[1])
            if raw_span:
                raw_slice = raw_text[raw_span[0] : raw_span[1]]
                if raw_slice != evidence:
                    rel["x_original_evidence_text_before_clean_offset"] = evidence
                    stats["relation_evidence_repaired_from_clean"] += 1
                rel["evidence_text"] = raw_slice
                rel["char_start"], rel["char_end"] = raw_span
                rel["x_offset_repair_method"] = evidence_span[2]
                stats["relation_offset_repaired_from_clean"] += 1
        elif evidence:
            notes.append(
                {
                    "source_id": source_id,
                    "record_kind": "relation",
                    "index": idx,
                    "reason": "evidence_not_found_in_clean",
                    "text": evidence[:120],
                }
            )

    for idx, ent in enumerate(candidate.get("entity_mentions", []), start=1):
        if ent.get("char_start") is None or ent.get("char_end") is None or (
            ent.get("evidence_text") and ent.get("evidence_text") not in raw_text
        ):
            fix_entity(ent, idx)
    for idx, rel in enumerate(candidate.get("relation_assertions", []), start=1):
        if rel.get("char_start") is None or rel.get("char_end") is None or (
            rel.get("evidence_text") and rel.get("evidence_text") not in raw_text
        ):
            fix_relation(rel, idx)
    report = {
        "source_id": source_id,
        "stats": dict(stats),
        "notes": notes,
    }
    return candidate, report


def prepare_relation_for_append(
    rel: Dict[str, Any],
    entities: List[Dict[str, Any]],
    source_type: Optional[str] = None,
) -> bool:
    mention_by_id, mention_by_text = entity_lookup_tables(entities)
    subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
    if not subj or not obj:
        return False
    if coerce_invalid_predicate(rel, subj, obj, source_type):
        mention_by_id, mention_by_text = entity_lookup_tables(entities)
        subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
        if not subj or not obj:
            return False
    if relation_types_valid(rel.get("predicate"), subj, obj):
        return True
    if rel.get("predicate") in RELATION_TYPE_RULES and relation_types_valid(rel.get("predicate"), obj, subj):
        reverse_relation_endpoints(rel)
        link_relation_endpoints(rel, mention_by_id, mention_by_text)
        return True
    return False


def deterministic_repair_payload(
    payload: Dict[str, Any],
    *,
    source_id: Optional[str] = None,
    preserve_unexpressed: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    candidate = json.loads(json.dumps(payload, ensure_ascii=False))
    normalize_extraction_payload(candidate)
    source = candidate.get("source_record", {})
    source_id = source_id or source.get("source_id")
    source_type = source.get("source_type")
    text = source.get("transcribed_text", "")
    before_serialized = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    before_errors = validate_extraction_payload(candidate)
    entities, relations = extraction_collections(candidate)
    report: Dict[str, Any] = {
        "source_id": source_id,
        "created_at": utc_now(),
        "before_error_count": len(before_errors),
        "before_errors_by_code": count_by(before_errors, "code"),
        "actions": [],
    }

    def add_action(action: str, record_id: Any, reason: str, **extra: Any) -> None:
        row = {"action": action, "record_id": record_id, "reason": reason}
        row.update(extra)
        report["actions"].append(row)

    seen_entities: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    mention_replacements: Dict[str, str] = {}
    unique_entities: List[Dict[str, Any]] = []
    for ent in entities:
        if repair_entity_evidence(text, ent):
            add_action("repair_entity_evidence", ent.get("mention_id"), "exact_or_minimal_evidence_recovered")
        signature = entity_duplicate_signature(ent)
        if any(signature) and signature in seen_entities:
            kept = seen_entities[signature]
            if ent.get("mention_id") and kept.get("mention_id"):
                mention_replacements[str(ent["mention_id"])] = str(kept["mention_id"])
            add_action(
                "delete_duplicate_entity",
                ent.get("mention_id"),
                "duplicate_entity_signature",
                kept_mention_id=kept.get("mention_id"),
            )
            continue
        if any(signature):
            seen_entities[signature] = ent
        unique_entities.append(ent)
    entities[:] = unique_entities
    quarantined_mention_ids = set()
    kept_offset_entities: List[Dict[str, Any]] = []
    for ent in entities:
        if repair_unlocated_entity_to_anchor(text, ent):
            add_action("repair_entity_anchor", ent.get("mention_id"), "anchor_from_evidence_or_raw_property")
        if ent.get("mention_id") and not entity_has_valid_offset(text, ent):
            quarantined_mention_ids.add(str(ent.get("mention_id")))
            quarantine_record(candidate, "entity", ent, "entity_offset_unresolved")
            add_action("quarantine_entity", ent.get("mention_id"), "entity_offset_unresolved")
            continue
        kept_offset_entities.append(ent)
    entities[:] = kept_offset_entities
    for rel in relations:
        if rel.get("subject_mention_id") in mention_replacements:
            old = rel.get("subject_mention_id")
            rel["subject_mention_id"] = mention_replacements[str(old)]
            add_action("remap_relation_subject", rel.get("relation_id"), "duplicate_entity_removed", old_mention_id=old)
        if rel.get("object_mention_id") in mention_replacements:
            old = rel.get("object_mention_id")
            rel["object_mention_id"] = mention_replacements[str(old)]
            add_action("remap_relation_object", rel.get("relation_id"), "duplicate_entity_removed", old_mention_id=old)

    mention_by_id, mention_by_text = entity_lookup_tables(entities)
    kept_relations: List[Dict[str, Any]] = []
    for rel in relations:
        relation_id = rel.get("relation_id")
        if rel.get("subject_mention_id") in quarantined_mention_ids or rel.get("object_mention_id") in quarantined_mention_ids:
            if preserve_unexpressed:
                preserve_unexpressed_relation(candidate, rel, "relation_endpoint_quarantined", mention_by_id)
                quarantine_record(candidate, "relation", rel, "relation_endpoint_quarantined")
            add_action("delete_relation", relation_id, "relation_endpoint_quarantined")
            continue
        subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
        if not subj or not obj:
            if preserve_unexpressed:
                preserve_unexpressed_relation(candidate, rel, "broken_relation_reference", mention_by_id)
            add_action("delete_relation", relation_id, "broken_relation_reference")
            continue
        old_predicate = coerce_invalid_predicate(rel, subj, obj, source_type)
        if old_predicate:
            add_action(
                "rewrite_predicate",
                relation_id,
                "invalid_predicate_rewritten",
                old_predicate=old_predicate,
                new_predicate=rel.get("predicate"),
            )
            mention_by_id, mention_by_text = entity_lookup_tables(entities)
            subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
        predicate = rel.get("predicate")
        if predicate not in RELATION_PREDICATES:
            if preserve_unexpressed:
                preserve_unexpressed_relation(candidate, rel, "invalid_predicate_unmapped", mention_by_id)
            add_action("delete_relation", relation_id, "invalid_predicate_unmapped", predicate=predicate)
            continue
        if not relation_types_valid(predicate, subj, obj):
            subj, obj, alignment_action = ensure_relation_type_alignment(
                rel,
                subj,
                obj,
                candidate,
                str(source_id),
                "schema_role_alignment",
            )
            if alignment_action:
                add_action(
                    alignment_action,
                    relation_id,
                    "schema_role_alignment",
                    predicate=predicate,
                    subject_type=subj.get("entity_type") if subj else None,
                    object_type=obj.get("entity_type") if obj else None,
                )
                mention_by_id, mention_by_text = entity_lookup_tables(entities)
                subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
            if predicate in RELATION_TYPE_RULES and relation_types_valid(predicate, obj, subj):
                reverse_relation_endpoints(rel)
                subj, obj = link_relation_endpoints(rel, mention_by_id, mention_by_text)
                add_action("reverse_relation", relation_id, "relation_type_mismatch_reversed", predicate=predicate)
            elif not relation_types_valid(predicate, subj, obj):
                if preserve_unexpressed:
                    preserve_unexpressed_relation(candidate, rel, "relation_type_mismatch_unexpressible", mention_by_id)
                add_action(
                    "delete_relation",
                    relation_id,
                    "relation_type_mismatch_unexpressible",
                    predicate=predicate,
                    subject_type=subj.get("entity_type") if subj else None,
                    object_type=obj.get("entity_type") if obj else None,
                )
                continue
        if repair_relation_evidence(text, rel, subj, obj):
            add_action("repair_relation_evidence", relation_id, "exact_or_endpoint_span_evidence_recovered")
        if not relation_has_valid_evidence(text, rel):
            if preserve_unexpressed:
                preserve_unexpressed_relation(candidate, rel, "relation_evidence_unresolved", mention_by_id)
                quarantine_record(candidate, "relation", rel, "relation_evidence_unresolved")
            add_action("delete_relation", relation_id, "relation_evidence_unresolved")
            continue
        kept_relations.append(rel)
    relations[:] = kept_relations

    seen_relations: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    unique_relations: List[Dict[str, Any]] = []
    for rel in relations:
        signature = relation_duplicate_signature(rel)
        if any(signature) and signature in seen_relations:
            add_action(
                "delete_duplicate_relation",
                rel.get("relation_id"),
                "duplicate_relation_signature",
                kept_relation_id=seen_relations[signature].get("relation_id"),
            )
            continue
        if any(signature):
            seen_relations[signature] = rel
        unique_relations.append(rel)
    relations[:] = unique_relations

    normalize_extraction_payload(candidate)
    after_errors = validate_extraction_payload(candidate)
    after_serialized = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    report.update(
        {
            "after_error_count": len(after_errors),
            "after_errors_by_code": count_by(after_errors, "code"),
            "action_count": len(report["actions"]),
            "action_counts": count_by(report["actions"], "action"),
            "changed": before_serialized != after_serialized,
            "remaining_sample_errors": after_errors[:20],
        }
    )
    return candidate, report


def automated_repair_payload(
    payload: Dict[str, Any],
    *,
    source_id: Optional[str] = None,
    preserve_unexpressed: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    normalized = json.loads(json.dumps(payload, ensure_ascii=False))
    normalize_extraction_payload(normalized)
    before_errors = validate_extraction_payload(normalized)
    offset_fixed, offset_report = clean_offset_repair_payload(normalized)
    repaired, deterministic_report = deterministic_repair_payload(
        offset_fixed,
        source_id=source_id,
        preserve_unexpressed=preserve_unexpressed,
    )
    after_errors = validate_extraction_payload(repaired)
    report = {
        "source_id": source_id or repaired.get("source_record", {}).get("source_id"),
        "created_at": utc_now(),
        "before_error_count": len(before_errors),
        "before_errors_by_code": count_by(before_errors, "code"),
        "after_error_count": len(after_errors),
        "after_errors_by_code": count_by(after_errors, "code"),
        "offset_repair": offset_report,
        "deterministic_repair": deterministic_report,
        "action_count": deterministic_report.get("action_count", 0),
        "action_counts": deterministic_report.get("action_counts", {}),
        "changed": json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        != json.dumps(repaired, ensure_ascii=False, sort_keys=True),
        "remaining_sample_errors": after_errors[:20],
    }
    return repaired, report


def maybe_auto_repair_payload(
    payload: Dict[str, Any],
    source_id: str,
    stage: str,
    *,
    enabled: bool = True,
    persist: bool = True,
    preserve_unexpressed: bool = True,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    if not enabled:
        return payload, None
    repaired, report = automated_repair_payload(
        payload,
        source_id=source_id,
        preserve_unexpressed=preserve_unexpressed,
    )
    report["stage"] = stage
    if persist:
        write_json(AUTO_REPAIR_DIR / stage / f"{source_id}.json", report)
        append_jsonl(
            AUTO_REPAIR_DIR / "auto_repair_audit.jsonl",
            {
                "source_id": source_id,
                "stage": stage,
                "before_error_count": report.get("before_error_count"),
                "after_error_count": report.get("after_error_count"),
                "action_count": report.get("action_count"),
                "action_counts": report.get("action_counts"),
                "changed": report.get("changed"),
                "created_at": report.get("created_at"),
            },
        )
    return repaired, report


def summarize_auto_repair_report(report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not report:
        return {"enabled": False}
    offset_stats = {}
    offset_report = report.get("offset_repair")
    if isinstance(offset_report, dict):
        offset_stats = offset_report.get("stats", {})
    return {
        "enabled": True,
        "before_error_count": report.get("before_error_count"),
        "after_error_count": report.get("after_error_count"),
        "after_errors_by_code": report.get("after_errors_by_code", {}),
        "offset_stats": offset_stats,
        "action_count": report.get("action_count"),
        "action_counts": report.get("action_counts", {}),
        "changed": report.get("changed"),
    }


def apply_patch_payload(
    base_payload: Dict[str, Any],
    patch: Dict[str, Any],
    source_id: str,
    stage: str,
    persist: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply a Stage 2/3 correction patch without replacing the whole extraction."""
    candidate = json.loads(json.dumps(base_payload, ensure_ascii=False))
    entities, relations = extraction_collections(candidate)
    operations = patch.get("patch_operations", [])
    if not isinstance(operations, list):
        operations = []
    report: Dict[str, Any] = {
        "source_id": source_id,
        "stage": stage,
        "patch_stage": patch.get("patch_stage"),
        "review_summary": patch.get("review_summary"),
        "operation_count": len(operations),
        "applied": [],
        "skipped": [],
        "created_at": utc_now(),
    }
    for index, op in enumerate(operations, start=1):
        if not isinstance(op, dict):
            report["skipped"].append({"index": index, "reason": "operation_not_object"})
            continue
        kind = str(op.get("op") or "").strip()
        try:
            applied = apply_patch_operation(candidate, op, source_id, stage)
        except Exception as exc:  # keep patch application auditable instead of crashing batch.
            report["skipped"].append({"index": index, "op": kind, "reason": type(exc).__name__, "message": str(exc)})
            continue
        if applied:
            audit_row = {
                "source_id": source_id,
                "stage": stage,
                "index": index,
                "op": kind,
                "target_id": op.get("target_id"),
                "error_type": op.get("error_type"),
                "reason": op.get("reason"),
                "evidence_text": op.get("evidence_text"),
                "created_at": utc_now(),
            }
            report["applied"].append(audit_row)
            if persist:
                append_jsonl(PATCH_DIR / "patch_operation_audit.jsonl", audit_row)
        else:
            report["skipped"].append({"index": index, "op": kind, "reason": "target_not_found_or_invalid"})
    normalize_extraction_payload(candidate)
    set_stage_validation_status(candidate, stage)
    if persist:
        patch_report_path = PATCH_DIR / stage / f"{source_id}.patch_application.json"
        write_json(patch_report_path, report)
    return candidate, report


def apply_patch_operation(candidate: Dict[str, Any], op: Dict[str, Any], source_id: str, stage: str) -> bool:
    entities, relations = extraction_collections(candidate)
    source_type = candidate.get("source_record", {}).get("source_type")
    kind = str(op.get("op") or "").strip()
    target_id = op.get("target_id") or op.get("mention_id") or op.get("relation_id")
    if kind == "add_entity":
        ent = op.get("entity")
        if not isinstance(ent, dict):
            return False
        ent = dict(ent)
        if any(entity_duplicate_signature(existing) == entity_duplicate_signature(ent) for existing in entities):
            return False
        ent.setdefault("mention_id", next_entity_id(source_id, entities))
        ent.setdefault("source_id", source_id)
        ent.setdefault("note", op.get("reason"))
        ent.setdefault("x_patch_stage", stage)
        ent.setdefault("x_patch_error_type", op.get("error_type"))
        entities.append(ent)
        return True
    if kind == "update_entity":
        ent = find_by_id(entities, "mention_id", target_id)
        fields = op.get("fields")
        if ent is None or not isinstance(fields, dict):
            return False
        apply_allowed_fields(ent, fields, entity=True)
        ent["x_last_patch_stage"] = stage
        ent["x_last_patch_reason"] = op.get("reason")
        return True
    if kind == "delete_entity":
        ent = find_by_id(entities, "mention_id", target_id)
        if ent is None:
            return False
        entities[:] = [item for item in entities if item.get("mention_id") != target_id]
        relations[:] = [
            rel
            for rel in relations
            if rel.get("subject_mention_id") != target_id and rel.get("object_mention_id") != target_id
        ]
        return True
    if kind == "add_relation":
        rel = op.get("relation")
        if not isinstance(rel, dict):
            return False
        rel = dict(rel)
        if not prepare_relation_for_append(rel, entities, source_type):
            return False
        if any(relation_duplicate_signature(existing) == relation_duplicate_signature(rel) for existing in relations):
            return False
        rel.setdefault("relation_id", next_relation_id(source_id, relations))
        rel.setdefault("source_id", source_id)
        rel.setdefault("note", op.get("reason"))
        rel.setdefault("x_patch_stage", stage)
        rel.setdefault("x_patch_error_type", op.get("error_type"))
        relations.append(rel)
        return True
    if kind == "update_relation":
        rel = find_by_id(relations, "relation_id", target_id)
        fields = op.get("fields")
        if rel is None or not isinstance(fields, dict):
            return False
        apply_allowed_fields(rel, fields, entity=False)
        if "subject_text" in fields or "subject_mention_text" in fields:
            rel.pop("subject_mention_id", None)
        if "object_text" in fields or "object_mention_text" in fields:
            rel.pop("object_mention_id", None)
        rel["x_last_patch_stage"] = stage
        rel["x_last_patch_reason"] = op.get("reason")
        return True
    if kind == "delete_relation":
        rel = find_by_id(relations, "relation_id", target_id)
        if rel is None:
            return False
        relations[:] = [item for item in relations if item.get("relation_id") != target_id]
        return True
    return False


def find_by_id(records: List[Dict[str, Any]], id_field: str, target_id: Any) -> Optional[Dict[str, Any]]:
    if target_id is None:
        return None
    for record in records:
        if record.get(id_field) == target_id:
            return record
    return None


def apply_allowed_fields(record: Dict[str, Any], fields: Dict[str, Any], *, entity: bool) -> None:
    allowed = {
        "entity_type",
        "mention_text",
        "evidence_text",
        "raw_properties",
        "x_source_segment_type",
        "confidence",
        "note",
        "normalized_mention_text",
    } if entity else {
        "subject_text",
        "subject_mention_text",
        "predicate",
        "object_text",
        "object_mention_text",
        "evidence_text",
        "confidence",
        "qualifiers",
        "negation_flag",
        "note",
    }
    for key, value in fields.items():
        if key in allowed or key.startswith("x_"):
            record[key] = value


def import_one_stage_output_with_quality_gate(
    source_id: str,
    stage: str,
    *,
    auto_repair: bool = True,
) -> Tuple[bool, List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    out_path = ROOT / "reports" / "llm_outputs" / stage / f"{source_id}.json"
    per_path = PER_SOURCE_DIR / f"{source_id}.json"
    if not out_path.exists():
        raise SystemExit(f"Missing LLM output: {out_path}")
    previous = read_json(per_path)
    previous_errors = validate_extraction_payload(previous)
    extracted = read_json(out_path)
    if stage == "stage1":
        candidate = read_json(per_path)
        candidate["entity_mentions"] = extracted.get("entity_mentions", [])
        candidate["relation_assertions"] = extracted.get("relation_assertions", [])
        normalize_extraction_payload(candidate)
        set_stage_validation_status(candidate, stage)
    else:
        candidate, patch_report = apply_patch_payload(previous, extracted, source_id, stage)
    candidate, repair_report = maybe_auto_repair_payload(
        candidate,
        source_id,
        stage,
        enabled=auto_repair,
    )
    candidate_errors = validate_extraction_payload(candidate)
    rejected = False
    reason = None
    if stage in {"stage2", "stage3"} and len(candidate_errors) > len(previous_errors):
        rejected = True
        reason = "validation_error_count_worsened"
    prev_entities = len(previous.get("entity_mentions", []))
    cand_entities = len(candidate.get("entity_mentions", []))
    if stage in {"stage2", "stage3"} and prev_entities >= 5 and cand_entities < int(prev_entities * 0.7):
        rejected = True
        reason = "entity_count_dropped_too_much"
    if stage == "stage3" and previous_errors and len(candidate_errors) >= len(previous_errors):
        rejected = True
        reason = reason or "stage3_did_not_reduce_validation_errors"
    if rejected:
        rejected_path = out_path.with_suffix(".rejected.json")
        write_json(
            rejected_path,
            {
                "source_id": source_id,
                "stage": stage,
                "reason": reason,
                "previous_error_count": len(previous_errors),
                "candidate_error_count": len(candidate_errors),
                "previous_entity_count": prev_entities,
                "candidate_entity_count": cand_entities,
                "patch_report": patch_report if stage != "stage1" else None,
                "auto_repair_report": repair_report,
                "candidate": candidate,
            },
        )
        append_jsonl(
            ERROR_DIR / "stage_candidate_rejections.jsonl",
            {
                "source_id": source_id,
                "stage": stage,
                "reason": reason,
                "previous_error_count": len(previous_errors),
                "candidate_error_count": len(candidate_errors),
                "previous_entity_count": prev_entities,
                "candidate_entity_count": cand_entities,
                "rejected_path": str(rejected_path),
                "created_at": utc_now(),
            },
        )
        return False, previous_errors, repair_report
    write_json(per_path, candidate)
    return True, candidate_errors, repair_report


def stage_validation_errors(source_id: str, stage: str, errors: List[Dict[str, Any]]) -> None:
    if not errors:
        return
    path = ERROR_DIR / f"{stage}_validation_errors.jsonl"
    for error in errors:
        row = {
            **error,
            "stage": stage,
            "recorded_at": utc_now(),
        }
        append_jsonl(path, row)


def log_pipeline_failure(source_id: str, stage: str, error: BaseException, action: str = "recorded") -> None:
    row = {
        "source_id": source_id,
        "stage": stage,
        "error_type": type(error).__name__,
        "error_message": str(error),
        "traceback": "".join(traceback.format_exception(type(error), error, error.__traceback__)),
        "action": action,
        "created_at": utc_now(),
    }
    if isinstance(error, RemoteLLMError):
        row.update(
            {
                "provider": error.provider,
                "http_status": error.status_code,
                "remote_error_code": error.error_code,
                "retryable": error.retryable,
                "quota_exhausted": error.quota_exhausted,
            }
        )
    append_jsonl(ERROR_DIR / "pipeline_failures.jsonl", row)


def log_json_repair_queue(source_id: str, stage: str, raw_path: Path, error: BaseException) -> None:
    append_jsonl(
        ERROR_DIR / "json_repair_queue.jsonl",
        {
            "source_id": source_id,
            "stage": stage,
            "raw_path": str(raw_path),
            "error_type": type(error).__name__,
            "error_message": str(error),
            "created_at": utc_now(),
        },
    )


def run_llm_for_source(
    source_id: str,
    stage: str,
    timeout: int,
    config_path: Optional[str] = None,
    max_retries: Optional[int] = None,
    retry_sleep: Optional[float] = None,
) -> Path:
    config = load_config(config_path)
    cfg = stage_config(config, stage)
    prompt_path = Path(cfg.get("prompt") or default_prompt_for_stage(stage))
    if not prompt_path.is_absolute():
        prompt_path = ROOT / prompt_path
    prompt = load_prompt(prompt_path)
    per_path = PER_SOURCE_DIR / f"{source_id}.json"
    if not per_path.exists():
        raise SystemExit(f"Source file not found: {per_path}")
    payload = read_json(per_path)
    errors = validate_extraction_payload(payload) if stage != "stage1" else []
    output_dir = ROOT / "reports" / "llm_outputs" / stage
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / f"{source_id}.raw.txt"
    partial_path = output_dir / f"{source_id}.raw.partial.txt"
    out_path = output_dir / f"{source_id}.json"

    # Two-round batch strategy for stage2/stage3 with large entity counts
    BATCH_SIZE = 30
    entities = payload.get("entity_mentions", [])
    relations = payload.get("relation_assertions", [])

    if stage in ("stage2", "stage3") and len(entities) > BATCH_SIZE:
        entity_ops: List[Dict[str, Any]] = []
        relation_ops: List[Dict[str, Any]] = []
        batch_raw_parts: List[str] = []
        batch_count = (len(entities) + BATCH_SIZE - 1) // BATCH_SIZE
        last_error: Optional[BaseException] = None

        # ===== ROUND 1: Entity review (batched, each batch only sees its own entities + their relations) =====
        for batch_idx in range(batch_count):
            batch_start = batch_idx * BATCH_SIZE
            batch_end = batch_start + BATCH_SIZE
            batch_entities = entities[batch_start:batch_end]
            batch_mention_texts = {e.get("mention_text") for e in batch_entities if e.get("mention_text")}
            batch_relations = [
                r for r in relations
                if r.get("subject_text") in batch_mention_texts
                or r.get("object_text") in batch_mention_texts
            ]
            batch_payload = {
                "source_record": payload["source_record"],
                "entity_mentions": batch_entities,
                "relation_assertions": batch_relations,  # only this batch's relations to avoid phantom-entity hallucination
            }
            batch_errors = validate_extraction_payload(batch_payload) if stage != "stage1" else []
            batch_messages = messages_for_stage(prompt, batch_payload, stage, batch_errors)
            cfg["timeout"] = timeout
            if max_retries is not None:
                cfg["max_retries"] = max_retries
            if retry_sleep is not None:
                cfg["retry_sleep"] = retry_sleep
            batch_raw_path = output_dir / f"{source_id}.batch{batch_idx}.raw.txt"
            batch_partial_path = output_dir / f"{source_id}.batch{batch_idx}.raw.partial.txt"
            cfg["partial_output_path"] = str(batch_partial_path)
            try:
                batch_text = call_llm(batch_messages, cfg)
                batch_raw_path.write_text(batch_text, encoding="utf-8")
                if batch_partial_path.exists():
                    batch_partial_path.unlink()
                batch_parsed = parse_llm_json(batch_text)
                if isinstance(batch_parsed, dict):
                    batch_ops = batch_parsed.get("patch_operations", [])
                    if isinstance(batch_ops, list):
                        for op in batch_ops:
                            if isinstance(op, dict) and op.get("op") in ("add_entity", "update_entity", "delete_entity"):
                                entity_ops.append(op)
                batch_raw_parts.append(f"# ROUND1_BATCH {batch_idx}\n{batch_text}")
            except BaseException as exc:
                last_error = exc
                log_pipeline_failure(source_id, f"{stage}_round1_batch{batch_idx}", exc, action="continue")
                batch_raw_parts.append(f"# ROUND1_BATCH {batch_idx} FAILED: {exc}\n")
                continue

        # Apply entity ops in-memory so Round 2 sees the corrected entity set
        if entity_ops:
            round1_patch: Dict[str, Any] = {
                "source_id": source_id,
                "patch_stage": stage,
                "patch_operations": entity_ops,
            }
            intermediate_payload, _ = apply_patch_payload(
                payload, round1_patch, source_id, stage, persist=False,
            )
            updated_entities = intermediate_payload.get("entity_mentions", entities)
        else:
            updated_entities = entities

        # ===== ROUND 2: Relation review (batched by relations to avoid output truncation) =====
        ROUND2_REL_BATCH_SIZE = 20
        if len(relations) > ROUND2_REL_BATCH_SIZE:
            rel_batch_count = (len(relations) + ROUND2_REL_BATCH_SIZE - 1) // ROUND2_REL_BATCH_SIZE
            for rel_batch_idx in range(rel_batch_count):
                rel_start = rel_batch_idx * ROUND2_REL_BATCH_SIZE
                rel_end = rel_start + ROUND2_REL_BATCH_SIZE
                batch_relations = relations[rel_start:rel_end]
                round2_payload: Dict[str, Any] = {
                    "source_record": payload["source_record"],
                    "entity_mentions": updated_entities,
                    "relation_assertions": batch_relations,
                }
                round2_errors = validate_extraction_payload(round2_payload) if stage != "stage1" else []
                round2_messages = messages_for_stage(prompt, round2_payload, stage, round2_errors)
                round2_messages.append({
                    "role": "user",
                    "content": (
                        "IMPORTANT: This round focuses on RELATIONS only (batch {}/{}). "
                        "Review and correct the relations (add_relation, update_relation, delete_relation). "
                        "Entities have been reviewed and corrected in a prior round — do not add, update, or delete entities here."
                    ).format(rel_batch_idx + 1, rel_batch_count)
                })
                round2_batch_tag = f".relbatch{rel_batch_idx}"
                round2_raw_path = output_dir / f"{source_id}.round2{round2_batch_tag}.raw.txt"
                round2_partial_path = output_dir / f"{source_id}.round2{round2_batch_tag}.raw.partial.txt"
                cfg["partial_output_path"] = str(round2_partial_path)
                try:
                    round2_text = call_llm(round2_messages, cfg)
                    round2_raw_path.write_text(round2_text, encoding="utf-8")
                    if round2_partial_path.exists():
                        round2_partial_path.unlink()
                    round2_parsed = parse_llm_json(round2_text)
                    if isinstance(round2_parsed, dict):
                        round2_ops = round2_parsed.get("patch_operations", [])
                        if isinstance(round2_ops, list):
                            for op in round2_ops:
                                if isinstance(op, dict) and op.get("op") in ("add_relation", "update_relation", "delete_relation"):
                                    relation_ops.append(op)
                    batch_raw_parts.append(f"\n# ROUND2_RELBATCH_{rel_batch_idx}\n{round2_text}")
                except BaseException as exc:
                    last_error = exc
                    log_pipeline_failure(source_id, f"{stage}_round2_relbatch{rel_batch_idx}", exc, action="continue")
                    batch_raw_parts.append(f"\n# ROUND2_RELBATCH_{rel_batch_idx} FAILED: {exc}\n")
        else:
            # Few relations — single call is fine
            round2_payload: Dict[str, Any] = {
                "source_record": payload["source_record"],
                "entity_mentions": updated_entities,
                "relation_assertions": relations,
            }
            round2_errors = validate_extraction_payload(round2_payload) if stage != "stage1" else []
            round2_messages = messages_for_stage(prompt, round2_payload, stage, round2_errors)
            round2_messages.append({
                "role": "user",
                "content": (
                    "IMPORTANT: This round focuses on RELATIONS only. "
                    "Review and correct the relations (add_relation, update_relation, delete_relation). "
                    "Entities have been reviewed and corrected in a prior round — do not add, update, or delete entities here."
                )
            })
            round2_raw_path = output_dir / f"{source_id}.round2.raw.txt"
            round2_partial_path = output_dir / f"{source_id}.round2.raw.partial.txt"
            cfg["partial_output_path"] = str(round2_partial_path)
            try:
                round2_text = call_llm(round2_messages, cfg)
                round2_raw_path.write_text(round2_text, encoding="utf-8")
                if round2_partial_path.exists():
                    round2_partial_path.unlink()
                round2_parsed = parse_llm_json(round2_text)
                if isinstance(round2_parsed, dict):
                    round2_ops = round2_parsed.get("patch_operations", [])
                    if isinstance(round2_ops, list):
                        for op in round2_ops:
                            if isinstance(op, dict) and op.get("op") in ("add_relation", "update_relation", "delete_relation"):
                                relation_ops.append(op)
                batch_raw_parts.append(f"\n# ROUND2_RELATIONS\n{round2_text}")
            except BaseException as exc:
                last_error = exc
                log_pipeline_failure(source_id, f"{stage}_round2_relations", exc, action="continue")
                batch_raw_parts.append(f"\n# ROUND2_RELATIONS FAILED: {exc}\n")

        if not entity_ops and not relation_ops and last_error is not None:
            raise last_error

        all_patch_operations = entity_ops + relation_ops
        merged: Dict[str, Any] = {
            "source_id": source_id,
            "patch_stage": stage,
            "review_summary": (
                f"Round1: {len(entity_ops)} entity ops from {batch_count} batches; "
                f"Round2: {len(relation_ops)} relation ops"
            ),
            "patch_operations": all_patch_operations,
        }
        raw_path.write_text("\n\n".join(batch_raw_parts), encoding="utf-8")
        write_json(out_path, merged)
        if partial_path.exists():
            partial_path.unlink()
        return out_path

    cfg["timeout"] = timeout
    if max_retries is not None:
        cfg["max_retries"] = max_retries
    if retry_sleep is not None:
        cfg["retry_sleep"] = retry_sleep
    cfg["partial_output_path"] = str(partial_path)
    messages = messages_for_stage(prompt, payload, stage, errors)
    text = call_llm(messages, cfg)
    raw_path.write_text(text, encoding="utf-8")
    if partial_path.exists():
        partial_path.unlink()
    try:
        parsed = parse_llm_json(text)
    except json.JSONDecodeError as exc:
        log_json_repair_queue(source_id, stage, raw_path, exc)
        raise
    write_json(out_path, parsed)
    return out_path


def cmd_aggregate(args: argparse.Namespace) -> None:
    entities: List[Dict[str, Any]] = []
    relations: List[Dict[str, Any]] = []
    canonical_entities: List[Dict[str, Any]] = []
    canonical_links: List[Dict[str, Any]] = []
    for path in sorted(PER_SOURCE_DIR.glob("MAZU_DA_*.json")):
        payload = read_json(path)
        entities.extend(payload.get("entity_mentions", []))
        relations.extend(payload.get("relation_assertions", []))
        canonical_entities.extend(payload.get("canonical_entities", []))
        canonical_links.extend(payload.get("canonical_links", []))
    write_jsonl(GLOBAL_DIR / "entity_mentions.jsonl", entities)
    write_jsonl(GLOBAL_DIR / "relation_assertions.jsonl", relations)
    write_jsonl(GLOBAL_DIR / "canonical_entities.jsonl", canonical_entities)
    write_jsonl(GLOBAL_DIR / "canonical_links.jsonl", canonical_links)
    summary = {
        "created_at": utc_now(),
        "entity_mentions": len(entities),
        "relation_assertions": len(relations),
        "canonical_entities": len(canonical_entities),
        "canonical_links": len(canonical_links),
    }
    write_json(ROOT / "reports" / "aggregate_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_validate(args: argparse.Namespace) -> None:
    all_errors: List[Dict[str, Any]] = []
    source_count = 0
    for path in sorted(PER_SOURCE_DIR.glob("MAZU_DA_*.json")):
        payload = read_json(path)
        source_count += 1
        all_errors.extend(validate_extraction_payload(payload))
    summary = {
        "validated_at": utc_now(),
        "source_count": source_count,
        "error_count": len(all_errors),
        "errors_by_code": count_by(all_errors, "code"),
    }
    write_json(ROOT / "reports" / "validation_summary.json", summary)
    write_jsonl(ROOT / "reports" / "validation_errors.jsonl", all_errors)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.fail_on_error and all_errors:
        raise SystemExit(1)


def cmd_auto_repair(args: argparse.Namespace) -> None:
    ids = selected_source_ids(args)
    reports: List[Dict[str, Any]] = []
    for source_id in ids:
        per_path = PER_SOURCE_DIR / f"{source_id}.json"
        if not per_path.exists():
            reports.append({"source_id": source_id, "missing": True})
            continue
        payload = read_json(per_path)
        repaired, report = automated_repair_payload(
            payload,
            source_id=source_id,
            preserve_unexpressed=not getattr(args, "drop_unexpressed", False),
        )
        reports.append(report)
        if not args.dry_run:
            write_json(per_path, repaired)
            write_json(AUTO_REPAIR_DIR / "manual" / f"{source_id}.json", report)
            append_jsonl(
                AUTO_REPAIR_DIR / "auto_repair_audit.jsonl",
                {
                    "source_id": source_id,
                    "stage": "manual",
                    "before_error_count": report.get("before_error_count"),
                    "after_error_count": report.get("after_error_count"),
                    "action_count": report.get("action_count"),
                    "action_counts": report.get("action_counts"),
                    "changed": report.get("changed"),
                    "dry_run": False,
                    "created_at": report.get("created_at"),
                },
            )
    summary = {
        "created_at": utc_now(),
        "dry_run": args.dry_run,
        "source_count": len(ids),
        "before_error_count": sum(int(item.get("before_error_count", 0)) for item in reports),
        "after_error_count": sum(int(item.get("after_error_count", 0)) for item in reports),
        "action_counts": count_by(
            [
                action
                for report in reports
                for action in report.get("deterministic_repair", {}).get("actions", [])
                if isinstance(action, dict)
            ],
            "action",
        ),
        "reports": [
            {
                "source_id": report.get("source_id"),
                "before_error_count": report.get("before_error_count"),
                "after_error_count": report.get("after_error_count"),
                "action_count": report.get("action_count"),
                "action_counts": report.get("action_counts", {}),
                "changed": report.get("changed"),
            }
            for report in reports
        ],
    }
    out_path = AUTO_REPAIR_DIR / (
        f"auto_repair_dry_run_{utc_now().replace(':', '').replace('+', 'Z')}.json"
        if args.dry_run
        else "auto_repair_summary.json"
    )
    write_json(out_path, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def count_by(rows: Iterable[Dict[str, Any]], key: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for row in rows:
        value = str(row.get(key))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def cmd_export_release(args: argparse.Namespace) -> None:
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    for name in [
        "source_records_public.jsonl",
        "source_bibliography.jsonl",
        "entity_mentions.jsonl",
        "relation_assertions.jsonl",
        "canonical_entities.jsonl",
        "canonical_links.jsonl",
    ]:
        src = GLOBAL_DIR / name
        dst = RELEASE_DIR / name
        if src.exists():
            dst.write_bytes(src.read_bytes())
    manifest = {
        "created_at": utc_now(),
        "release_scope": "structured_data_and_short_evidence_only",
        "contains_full_transcribed_text": False,
        "files": [],
    }
    for path in sorted(RELEASE_DIR.glob("*")):
        if path.is_file():
            manifest["files"].append(
                {"name": path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
            )
    write_json(RELEASE_DIR / "manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def low_confidence_records(payload: Dict[str, Any], threshold: float) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for ent in payload.get("entity_mentions", []):
        value = ent.get("extraction_confidence")
        if isinstance(value, (int, float)) and value < threshold:
            records.append({"kind": "entity", "id": ent.get("mention_id"), "confidence": value})
    for rel in payload.get("relation_assertions", []):
        value = rel.get("confidence")
        if isinstance(value, (int, float)) and value < threshold:
            records.append({"kind": "relation", "id": rel.get("relation_id"), "confidence": value})
    return records


def cmd_run_pipeline(args: argparse.Namespace) -> None:
    apply_debug_fast(args)
    stages = ["stage1", "stage2", "stage3"]
    selected_stages = stages[stages.index(args.from_stage) : stages.index(args.through_stage) + 1]
    executed: List[Dict[str, Any]] = []
    for stage in selected_stages:
        if stage == "stage3" and not args.force_stage3:
            current = read_json(PER_SOURCE_DIR / f"{args.source_id}.json")
            errors = validate_extraction_payload(current)
            low_conf = low_confidence_records(current, args.low_confidence_threshold)
            if not errors and not low_conf:
                executed.append({"stage": stage, "skipped": True, "reason": "no errors or low-confidence records"})
                continue
        try:
            out_path = run_llm_for_source(
                args.source_id,
                stage,
                args.timeout,
                args.config,
                max_retries=args.max_retries,
                retry_sleep=args.retry_sleep,
            )
        except BaseException as exc:
            log_pipeline_failure(args.source_id, stage, exc, action="single_pipeline_failed")
            raise
        accepted, errors, repair_report = import_one_stage_output_with_quality_gate(
            args.source_id,
            stage,
            auto_repair=not getattr(args, "skip_auto_repair", False),
        )
        stage_validation_errors(args.source_id, stage, errors)
        executed.append(
            {
                "stage": stage,
                "output": str(out_path),
                "accepted": accepted,
                "validation_errors": len(errors),
                "auto_repair": summarize_auto_repair_report(repair_report),
            }
        )
        if errors and args.stop_on_error:
            break
    cmd_aggregate(argparse.Namespace())
    cmd_validate(argparse.Namespace(fail_on_error=False))
    cmd_export_release(argparse.Namespace())
    report = {"source_id": args.source_id, "completed_at": utc_now(), "executed": executed}
    write_json(ROOT / "reports" / f"pipeline_{args.source_id}.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def source_id_number(source_id: str) -> int:
    return int(source_id.rsplit("_", 1)[-1])


def selected_source_ids(args: argparse.Namespace) -> List[str]:
    paths = sorted(PER_SOURCE_DIR.glob("MAZU_DA_*.json"))
    ids = [path.stem for path in paths]
    if getattr(args, "source_id", None):
        ids = [str(args.source_id)]
    if args.source_id_from:
        start = source_id_number(args.source_id_from)
        ids = [sid for sid in ids if source_id_number(sid) >= start]
    if args.source_id_to:
        end = source_id_number(args.source_id_to)
        ids = [sid for sid in ids if source_id_number(sid) <= end]
    if getattr(args, "random_sample", False):
        rng = random.Random(getattr(args, "random_seed", 20260429))
        rng.shuffle(ids)
    if args.limit:
        ids = ids[: args.limit]
    if getattr(args, "random_sample", False):
        sample_path = ROOT / "reports" / "random_samples" / f"sample_{utc_now().replace(':', '').replace('+', 'Z')}.json"
        write_json(
            sample_path,
            {
                "created_at": utc_now(),
                "seed": getattr(args, "random_seed", 20260429),
                "limit": args.limit,
                "source_id_from": args.source_id_from,
                "source_id_to": args.source_id_to,
                "source_ids": ids,
            },
        )
        print(json.dumps({"random_sample_path": str(sample_path), "source_ids": ids}, ensure_ascii=False), flush=True)
    return ids


def pipeline_completed(source_id: str, through_stage: str) -> bool:
    report_path = ROOT / "reports" / f"pipeline_{source_id}.json"
    if not report_path.exists():
        return False
    report = read_json(report_path)
    stages = [entry.get("stage") for entry in report.get("executed", []) if not entry.get("skipped")]
    return through_stage in stages


def run_pipeline_for_source(args: argparse.Namespace, source_id: str) -> Dict[str, Any]:
    stages = ["stage1", "stage2", "stage3"]
    selected_stages = stages[stages.index(args.from_stage) : stages.index(args.through_stage) + 1]
    executed: List[Dict[str, Any]] = []
    for stage in selected_stages:
        if stage == "stage3" and not args.force_stage3:
            current = read_json(PER_SOURCE_DIR / f"{source_id}.json")
            errors = validate_extraction_payload(current)
            low_conf = low_confidence_records(current, args.low_confidence_threshold)
            if not errors and not low_conf:
                executed.append({"stage": stage, "skipped": True, "reason": "no errors or low-confidence records"})
                continue
        try:
            out_path = run_llm_for_source(
                source_id,
                stage,
                args.timeout,
                args.config,
                max_retries=args.max_retries,
                retry_sleep=args.retry_sleep,
            )
        except BaseException as exc:
            log_pipeline_failure(source_id, stage, exc, action="stage_failed")
            raise
        accepted, errors, repair_report = import_one_stage_output_with_quality_gate(
            source_id,
            stage,
            auto_repair=not getattr(args, "skip_auto_repair", False),
        )
        stage_validation_errors(source_id, stage, errors)
        executed.append(
            {
                "stage": stage,
                "output": str(out_path),
                "accepted": accepted,
                "validation_errors": len(errors),
                "auto_repair": summarize_auto_repair_report(repair_report),
            }
        )
        if errors and args.stop_on_error:
            break
        time.sleep(args.sleep_between_stages)
    report = {"source_id": source_id, "completed_at": utc_now(), "executed": executed}
    write_json(ROOT / "reports" / f"pipeline_{source_id}.json", report)
    return report


def cmd_run_pipeline_batch(args: argparse.Namespace) -> None:
    apply_debug_fast(args)
    ids = selected_source_ids(args)
    reports: List[Dict[str, Any]] = []
    request_count = 0
    for index, source_id in enumerate(ids, start=1):
        if args.resume and pipeline_completed(source_id, args.through_stage):
            reports.append({"source_id": source_id, "skipped": True, "reason": "completed"})
            continue
        if request_count >= args.soft_request_limit:
            reports.append({"source_id": source_id, "skipped": True, "reason": "soft_request_limit_reached"})
            break
        try:
            report = run_pipeline_for_source(args, source_id)
            reports.append(report)
            request_count += sum(1 for item in report.get("executed", []) if not item.get("skipped"))
            print(json.dumps({"batch_index": index, **report}, ensure_ascii=False))
        except BaseException as exc:
            log_pipeline_failure(source_id, "pipeline", exc, action="continue")
            reports.append({"source_id": source_id, "failed": True, "error_type": type(exc).__name__, "error_message": str(exc)})
            print(json.dumps(reports[-1], ensure_ascii=False))
            if isinstance(exc, RemoteLLMError) and exc.quota_exhausted:
                reports[-1]["action"] = "batch_stopped_quota_exhausted"
                break
            if args.stop_on_error:
                break
        time.sleep(args.sleep_between_documents)
    cmd_aggregate(argparse.Namespace())
    cmd_validate(argparse.Namespace(fail_on_error=False))
    cmd_export_release(argparse.Namespace())
    summary = {
        "created_at": utc_now(),
        "requested_sources": len(ids),
        "reports": reports,
        "request_count_estimate": request_count,
    }
    write_json(ROOT / "reports" / "batch_summary.json", summary)
    generate_prompt_revision_candidates()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_run_status(args: argparse.Namespace) -> None:
    events = read_jsonl(MONITOR_DIR / "remote_call_events.jsonl")
    failures = read_jsonl(ERROR_DIR / "pipeline_failures.jsonl")
    latest_events = events[-args.tail :] if args.tail else events[-20:]
    active_by_request: Dict[str, Dict[str, Any]] = {}
    finished = {"remote_request_finished", "remote_request_failed"}
    for event in events:
        request_id = str(event.get("request_id") or "")
        if not request_id:
            continue
        if event.get("event") == "remote_request_started":
            active_by_request[request_id] = event
        elif event.get("event") in finished:
            active_by_request.pop(request_id, None)
        elif request_id in active_by_request:
            active_by_request[request_id]["last_event"] = event
    summary = {
        "checked_at": utc_now(),
        "active_remote_requests_seen_in_log": list(active_by_request.values()),
        "latest_events": latest_events,
        "latest_failures": failures[-args.tail :] if args.tail else failures[-20:],
        "batch_summary_path": str(ROOT / "reports" / "batch_summary.json"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def apply_debug_fast(args: argparse.Namespace) -> None:
    if not getattr(args, "debug_fast", False):
        return
    args.timeout = min(int(args.timeout), 90)
    args.max_retries = 0
    args.retry_sleep = 0
    args.sleep_between_documents = min(float(getattr(args, "sleep_between_documents", 0)), 1)
    args.sleep_between_stages = min(float(getattr(args, "sleep_between_stages", 0)), 0.2)


def generate_prompt_revision_candidates() -> None:
    rows: List[Dict[str, Any]] = []
    for path in sorted(ERROR_DIR.glob("*_validation_errors.jsonl")):
        rows.extend(read_jsonl(path))
    if not rows:
        write_jsonl(ERROR_DIR / "prompt_revision_candidates.jsonl", [])
        return
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        code = row.get("code", "unknown")
        grouped.setdefault(code, []).append(row)
    suggestions = {
        "relation_type_mismatch": "强化关系类型约束，例如 Participated_In 的宾语必须是 Event；重修、创建、续修、刻印、编纂等动作必须保留为 Event。",
        "entity_evidence_not_found": "要求 evidence_text 必须逐字来自 transcribed_text；对校记换行保持原文，不要压平换行。",
        "relation_evidence_not_found": "要求关系 evidence_text 必须逐字来自 transcribed_text，或缩短为最小可回溯片段。",
        "invalid_raw_property": "提示模型 raw_properties 只使用 schema 允许字段，其他字段使用 x_ 前缀。",
        "invalid_predicate": "提示模型只能使用 schema 枚举谓词，禁止自造谓词。",
    }
    candidates = []
    for code, items in sorted(grouped.items(), key=lambda kv: len(kv[1]), reverse=True):
        candidates.append(
            {
                "error_code": code,
                "count": len(items),
                "affected_sources": sorted({str(item.get("source_id")) for item in items})[:50],
                "suggested_prompt_rule": suggestions.get(code, "检查该错误类型的高频样本，并将约束写入对应阶段提示词。"),
                "created_at": utc_now(),
            }
        )
    write_jsonl(ERROR_DIR / "prompt_revision_candidates.jsonl", candidates)


def candidate_payload_from_stage_output(source_id: str, stage: str) -> Optional[Dict[str, Any]]:
    per_path = PER_SOURCE_DIR / f"{source_id}.json"
    out_path = ROOT / "reports" / "llm_outputs" / stage / f"{source_id}.json"
    if not per_path.exists() or not out_path.exists():
        return None
    base = read_json(per_path)
    candidate = {
        "source_record": dict(base["source_record"]),
        "entity_mentions": [],
        "relation_assertions": [],
        "canonical_entities": [],
        "canonical_links": [],
    }
    extracted = read_json(out_path)
    if stage == "stage1":
        candidate["entity_mentions"] = extracted.get("entity_mentions", [])
        candidate["relation_assertions"] = extracted.get("relation_assertions", [])
        normalize_extraction_payload(candidate)
        set_stage_validation_status(candidate, stage)
    else:
        candidate, _report = apply_patch_payload(base, extracted, source_id, stage, persist=False)
    return candidate


def summarize_payload_quality(payload: Dict[str, Any]) -> Dict[str, Any]:
    errors = validate_extraction_payload(payload)
    invalid_predicates = sorted(
        {
            str(rel.get("predicate"))
            for rel in payload.get("relation_assertions", [])
            if rel.get("predicate") not in RELATION_PREDICATES
        }
    )
    segment_counts: Dict[str, int] = {}
    for ent in payload.get("entity_mentions", []):
        segment = str(ent.get("x_source_segment_type") or "missing")
        segment_counts[segment] = segment_counts.get(segment, 0) + 1
    return {
        "entity_count": len(payload.get("entity_mentions", [])),
        "relation_count": len(payload.get("relation_assertions", [])),
        "error_count": len(errors),
        "errors_by_code": count_by(errors, "code"),
        "invalid_predicates": invalid_predicates,
        "entity_segments": dict(sorted(segment_counts.items())),
        "sample_errors": errors[:20],
    }


def cmd_analyze_source(args: argparse.Namespace) -> None:
    per_path = PER_SOURCE_DIR / f"{args.source_id}.json"
    if not per_path.exists():
        raise SystemExit(f"Source file not found: {per_path}")
    current = read_json(per_path)
    report: Dict[str, Any] = {
        "source_id": args.source_id,
        "created_at": utc_now(),
        "source_text_length": len(current.get("source_record", {}).get("transcribed_text", "")),
        "stage1_context_budget": long_text_budget_for_source(args.source_id, args.config),
        "current_working_payload": summarize_payload_quality(current),
        "stage_outputs": {},
    }
    for stage in ("stage1", "stage2", "stage3"):
        candidate = candidate_payload_from_stage_output(args.source_id, stage)
        if candidate is None:
            report["stage_outputs"][stage] = {"missing": True}
        else:
            out_path = ROOT / "reports" / "llm_outputs" / stage / f"{args.source_id}.json"
            raw_path = ROOT / "reports" / "llm_outputs" / stage / f"{args.source_id}.raw.txt"
            metrics = summarize_payload_quality(candidate)
            metrics.update(
                {
                    "missing": False,
                    "json_path": str(out_path),
                    "raw_path": str(raw_path),
                    "raw_bytes": raw_path.stat().st_size if raw_path.exists() else 0,
                }
            )
            report["stage_outputs"][stage] = metrics
    report["diagnosis"] = diagnose_stage_failures(report)
    out = ROOT / "reports" / "source_analysis" / f"{args.source_id}_stage_quality.json"
    write_json(out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def cmd_plan_long_source(args: argparse.Namespace) -> None:
    report = long_text_budget_for_source(args.source_id, args.config)
    out = ROOT / "reports" / "source_analysis" / f"{args.source_id}_context_budget.json"
    write_json(out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def diagnose_stage_failures(report: Dict[str, Any]) -> List[str]:
    diagnosis: List[str] = []
    budget = report.get("stage1_context_budget", {})
    if budget and budget.get("fits_input_window"):
        diagnosis.append(
            "stage1 input fits the configured model context; long-text failures should be treated as output max-token / output-structure issues, not input context overflow."
        )
    elif budget:
        diagnosis.append("stage1 input exceeds the safe context budget; chunking is required for input feasibility.")
    stages = report.get("stage_outputs", {})
    for stage in ("stage1", "stage2", "stage3"):
        metrics = stages.get(stage, {})
        if metrics.get("missing"):
            diagnosis.append(f"{stage}: no output file found.")
            continue
        errors_by_code = metrics.get("errors_by_code", {})
        if metrics.get("invalid_predicates"):
            diagnosis.append(f"{stage}: schema drift; invalid predicates {metrics['invalid_predicates']}.")
        if errors_by_code.get("entity_evidence_not_found") or errors_by_code.get("relation_evidence_not_found"):
            diagnosis.append(f"{stage}: evidence drift; model copied or composed text not exactly present in transcribed_text.")
        if errors_by_code.get("broken_relation_reference"):
            diagnosis.append(f"{stage}: relation binding failed; subject/object text was not present in entity_mentions.")
        if errors_by_code.get("relation_type_mismatch"):
            diagnosis.append(f"{stage}: relation type constraint failed; often caused by missing Event entities.")
        if errors_by_code.get("entity_missing_offset") or errors_by_code.get("relation_missing_offset"):
            diagnosis.append(f"{stage}: offset repair failed because mention/evidence text could not be located exactly.")
    s1 = stages.get("stage1", {})
    s2 = stages.get("stage2", {})
    s3 = stages.get("stage3", {})
    if not s1.get("missing") and not s2.get("missing") and s2.get("error_count", 0) > s1.get("error_count", 0):
        diagnosis.append("stage2 worsened validation quality; review prompt should be tightened before batch use.")
    if not s2.get("missing") and not s3.get("missing") and s3.get("error_count", 0) >= s2.get("error_count", 0):
        diagnosis.append("stage3 did not reduce validation errors; adjudication should be limited to failing records.")
    return diagnosis


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mazu Scientific Data extraction pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("split-sources")
    p.add_argument("--input", default=str(RAW_TEXT))
    p.set_defaults(func=cmd_split_sources)

    p = sub.add_parser("prepare-requests")
    p.add_argument("--stage", default="stage1")
    p.add_argument("--prompt", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--config", default=None)
    p.add_argument("--source-id", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=cmd_prepare_requests)

    p = sub.add_parser("run-llm")
    p.add_argument("--stage", default="stage1")
    p.add_argument("--prompt", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--config", default=None)
    p.add_argument("--api-key-env", default="DEEPSEEK_API_KEY", help="Deprecated; use config instead.")
    p.add_argument("--source-id", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--sleep", type=float, default=0.2)
    p.set_defaults(func=cmd_run_llm)

    p = sub.add_parser("import-llm-outputs")
    p.add_argument("--input-dir", required=True)
    p.add_argument("--stage", default="stage1")
    p.add_argument("--skip-auto-repair", action="store_true")
    p.set_defaults(func=cmd_import_llm_outputs)

    p = sub.add_parser("aggregate")
    p.set_defaults(func=cmd_aggregate)

    p = sub.add_parser("validate")
    p.add_argument("--fail-on-error", action="store_true")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("auto-repair")
    p.add_argument("--source-id", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--source-id-from", default=None)
    p.add_argument("--source-id-to", default=None)
    p.add_argument("--random-sample", action="store_true")
    p.add_argument("--random-seed", type=int, default=20260429)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--drop-unexpressed", action="store_true")
    p.set_defaults(func=cmd_auto_repair)

    p = sub.add_parser("export-release")
    p.set_defaults(func=cmd_export_release)

    p = sub.add_parser("run-pipeline")
    p.add_argument("--source-id", required=True)
    p.add_argument("--from-stage", default="stage1", choices=["stage1", "stage2", "stage3"])
    p.add_argument("--through-stage", default="stage3", choices=["stage1", "stage2", "stage3"])
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--config", default=None)
    p.add_argument("--max-retries", type=int, default=None)
    p.add_argument("--retry-sleep", type=float, default=None)
    p.add_argument("--debug-fast", action="store_true")
    p.add_argument("--force-stage3", action="store_true")
    p.add_argument("--stop-on-error", action="store_true")
    p.add_argument("--low-confidence-threshold", type=float, default=0.2)
    p.add_argument("--sleep-between-stages", type=float, default=0)
    p.add_argument("--skip-auto-repair", action="store_true")
    p.set_defaults(func=cmd_run_pipeline)

    p = sub.add_parser("run-pipeline-batch")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--source-id-from", default=None)
    p.add_argument("--source-id-to", default=None)
    p.add_argument("--from-stage", default="stage1", choices=["stage1", "stage2", "stage3"])
    p.add_argument("--through-stage", default="stage3", choices=["stage1", "stage2", "stage3"])
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--config", default=None)
    p.add_argument("--max-retries", type=int, default=None)
    p.add_argument("--retry-sleep", type=float, default=None)
    p.add_argument("--debug-fast", action="store_true")
    p.add_argument("--force-stage3", action="store_true")
    p.add_argument("--stop-on-error", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--random-sample", action="store_true")
    p.add_argument("--random-seed", type=int, default=20260429)
    p.add_argument("--soft-request-limit", type=int, default=950)
    p.add_argument("--sleep-between-documents", type=float, default=10)
    p.add_argument("--sleep-between-stages", type=float, default=1)
    p.add_argument("--low-confidence-threshold", type=float, default=0.2)
    p.add_argument("--skip-auto-repair", action="store_true")
    p.set_defaults(func=cmd_run_pipeline_batch)

    p = sub.add_parser("analyze-source")
    p.add_argument("--source-id", required=True)
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_analyze_source)

    p = sub.add_parser("plan-long-source")
    p.add_argument("--source-id", required=True)
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_plan_long_source)

    p = sub.add_parser("run-status")
    p.add_argument("--tail", type=int, default=20)
    p.set_defaults(func=cmd_run_status)

    return parser


def _parse_global_root(argv: Optional[List[str]]):
    """先取全局的 --root / --workspace / --per-source-dir。

    它们必须写在子命令之前（argparse 对顶层选项的常规要求）。子命令的默认值
    （如 split-sources 的 --input）依赖已落定的工作区路径，所以要先定工作区、
    再建子命令解析器。
    """
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--root", default=None)
    pre.add_argument("--workspace", default=DEFAULT_WORKSPACE)
    pre.add_argument("--per-source-dir", default=None)
    known, rest = pre.parse_known_args(sys.argv[1:] if argv is None else list(argv))
    return known, rest


def main(argv: Optional[List[str]] = None) -> None:
    known, rest = _parse_global_root(argv)
    set_root(_project_root(known.root), known.workspace, known.per_source_dir)
    parser = build_parser()
    args = parser.parse_args(rest)
    args.func(args)


if __name__ == "__main__":
    main(sys.argv[1:])
