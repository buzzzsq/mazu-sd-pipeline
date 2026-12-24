import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/02_volume_disambiguation"))
from split_parent_guard import (
    UnresolvedSplitReference, effective_candidates, resolve_mention, retired_entities,
    validate_active_export, validate_merge_map,
)


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.entities = [
            {"canonical_id": "A", "deprecated": True},
            {"canonical_id": "B", "split_into": ["C", "D"]},
            {"canonical_id": "C"}, {"canonical_id": "D"}, {"canonical_id": "E"},
        ]
        self.index = {row["canonical_id"]: row for row in self.entities}

    def test_retired(self):
        retired = retired_entities(self.entities)
        self.assertEqual(retired, {"A", "B"})
        self.assertEqual(effective_candidates(self.entities, retired), self.entities[2:])
        with self.assertRaises(UnresolvedSplitReference):
            validate_active_export(self.entities, [{"canonical_id": "A"}], {"B"})

    def test_chain(self):
        link = {"canonical_id": "A", "mention_id": "m1"}
        result = resolve_mention(link, {"A": "C", "C": "D"}, {"B"}, self.index)
        self.assertEqual(result["canonical_id"], "D")
        self.assertEqual(result["x_redirected_from"], "A")
        self.assertEqual(link["canonical_id"], "A")

    def test_invalid_targets(self):
        for mapping in ({"C": "A"}, {"C": "B"}, {"C": "D", "D": "C"}, {"C": "X"}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                validate_merge_map(mapping, self.entities, {"B"})

    def test_split(self):
        link = {"canonical_id": "B", "mention_id": "m2"}
        with self.assertRaises(UnresolvedSplitReference):
            resolve_mention(link, {}, {"B"}, self.index)
        decisions = {"m2": {"decision": "existing", "target_canonical_id": "D"}}
        result = resolve_mention(link, {}, {"B"}, self.index, decisions)
        self.assertEqual(result["canonical_id"], "D")
        decisions["m2"]["target_canonical_id"] = "E"
        with self.assertRaises(UnresolvedSplitReference):
            resolve_mention(link, {}, {"B"}, self.index, decisions)
