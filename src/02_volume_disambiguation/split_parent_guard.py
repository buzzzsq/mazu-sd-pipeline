"""Keep inactive entities out of candidate sets and resolved mention links."""
import json
from pathlib import Path


class UnresolvedSplitReference(ValueError):
    """A mention has no unambiguous active target."""


def retired_entities(entities, history_root=None):
    retired = {
        row["canonical_id"] for row in entities
        if row.get("deprecated") or row.get("split_into")
    }
    if history_root is None:
        return retired
    root = Path(history_root)
    splits = root / "release/split_map.json"
    if splits.is_file():
        retired.update(json.loads(splits.read_text(encoding="utf-8-sig")))
    for relative in ("audit/merge_map.jsonl", "release/canonical_entities.jsonl"):
        path = root / relative
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                if record.get("original_canonical_id") and record.get("new_canonical_ids"):
                    retired.add(record["original_canonical_id"])
                if record.get("canonical_id") and (record.get("deprecated") or record.get("split_into")):
                    retired.add(record["canonical_id"])
    return retired


def effective_candidates(entities, retired):
    return [e for e in entities if e["canonical_id"] not in retired
            and not e.get("deprecated") and not e.get("split_into")]


def terminal_target(start, mapping, stops):
    seen = set()
    current = start
    while current in mapping and current not in stops:
        if current in seen:
            raise ValueError("Cyclic merge chain: " + start)
        seen.add(current)
        current = mapping[current]
    return current


def check_target(target, byid, split_parents):
    entity = byid.get(target)
    if (not entity or target in split_parents or entity.get("deprecated")
            or entity.get("split_into")):
        raise UnresolvedSplitReference("Inactive or missing target: " + target)


def validate_merge_map(mapping, entities, split_parents):
    byid = {e["canonical_id"]: e for e in entities}
    for old in mapping:
        check_target(terminal_target(old, mapping, ()), byid, split_parents)
    return mapping


def resolve_mention(link, mapping, split_parents, byid, decisions=None):
    original = link["canonical_id"]
    current = terminal_target(original, mapping, split_parents)
    if current in split_parents:
        decision = (decisions or {}).get(link["mention_id"])
        if not decision or decision.get("decision") != "existing":
            raise UnresolvedSplitReference("Missing split assignment: " + link["mention_id"])
        children = byid.get(current, {}).get("split_into")
        current = decision["target_canonical_id"]
        if children and current not in children:
            raise UnresolvedSplitReference("Invalid split assignment: " + link["mention_id"])
    check_target(current, byid, split_parents)
    result = dict(link, canonical_id=current)
    if original != current:
        result["x_redirected_from"] = link.get("x_redirected_from") or original
    return result


def validate_active_export(entities, links, split_parents):
    byid = {e["canonical_id"]: e for e in entities}
    for link in links:
        check_target(link["canonical_id"], byid, split_parents)
    return True
