"""Schema and source-type rule registry for the Mazu extraction pipeline."""

from __future__ import annotations

from typing import Optional


ENTITY_TYPES = {
    "Person",
    "Deity",
    "Location",
    "Event",
    "Time",
    "Artifact",
    "Temple",
    "HonorificTitle",
    "Concept",
    "Organization",
}

RELATION_PREDICATES = {
    "Occurred_At",
    "Occurred_On",
    "Located_In",
    "Precedes",
    "Participated_In",
    "Affiliated_With",
    "Based_In",
    "Authored_By",
    "Commissioned_By",
    "Sponsored_By",
    "Awarded_To",
    "Issued_By",
    "Dedicated_To",
    "Venerated_In",
    "Enshrined_At",
    "Split_From",
    "Accompanied_By",
    "Has_Divine_Function",
    "Recorded_In",
    "Depicts",
    "Has_Function",
    "Passed_Through",
    "Apotheosized_As",
}

RELATION_TYPE_RULES = {
    "Participated_In": ({"Person", "Deity", "Organization"}, {"Event"}),
    "Occurred_At": ({"Event"}, {"Location", "Temple"}),
    "Occurred_On": ({"Event"}, {"Time"}),
    "Located_In": ({"Artifact", "Location", "Organization", "Event", "Temple"}, {"Location", "Temple"}),
    "Awarded_To": ({"HonorificTitle", "Event"}, {"Deity", "Person"}),
    "Issued_By": ({"HonorificTitle", "Event"}, {"Person", "Organization"}),
    "Dedicated_To": ({"Artifact", "Event", "Temple"}, {"Deity", "Person"}),
    "Venerated_In": ({"Deity", "Person"}, {"Artifact", "Temple"}),
    "Enshrined_At": ({"Deity", "Person"}, {"Artifact", "Location", "Temple"}),
    "Recorded_In": ({"Event", "Person", "Deity", "Artifact", "Location", "Temple"}, {"Artifact"}),
    "Split_From": ({"Artifact", "Deity"}, {"Artifact", "Deity"}),
    "Accompanied_By": ({"Deity", "Person"}, {"Deity", "Person"}),
    "Has_Divine_Function": ({"Deity"}, {"Concept"}),
    "Has_Function": ({"Artifact", "Organization", "Deity", "Temple"}, {"Concept"}),
    "Depicts": ({"Artifact"}, {"Event", "Deity", "Person", "Concept"}),
    "Passed_Through": ({"Person", "Deity", "Organization", "Event"}, {"Location", "Temple"}),
    "Apotheosized_As": ({"Person"}, {"Deity"}),
    "Commissioned_By": ({"Event", "Artifact", "Temple"}, {"Person", "Organization"}),
    "Sponsored_By": ({"Event", "Artifact", "Temple"}, {"Person", "Organization"}),
    "Authored_By": ({"Artifact"}, {"Person", "Organization"}),
    "Affiliated_With": ({"Person", "Organization"}, {"Organization", "Location", "Temple"}),
    "Based_In": ({"Person", "Organization", "Deity"}, {"Location", "Temple"}),
    "Precedes": ({"Event", "Time"}, {"Event", "Time"}),
}

RAW_PROPERTY_KEYS = {
    "Person": {"name_raw", "alias_raw", "role_or_title_raw", "affiliation_raw"},
    "Deity": {"name_raw", "honorific_title_raw"},
    "Location": {"name_raw", "hierarchy_raw"},
    "Event": {"name_raw", "event_type_raw", "time_expression_raw", "location_expression_raw"},
    "Time": {"raw_text", "nianhao", "ganzhi"},
    "Artifact": {"title_raw", "artifact_type_raw", "author_raw", "creation_time_literal"},
    "Temple": {"name_raw", "temple_type_raw", "deity_raw", "location_raw"},
    "HonorificTitle": {"title_raw", "issuer_raw"},
    "Concept": {"name_raw"},
    "Organization": {"name_raw", "org_type_raw"},
}

RAW_PROPERTY_ALIASES = {
    "Person": {"role_raw": "role_or_title_raw", "title_raw": "role_or_title_raw"},
    "Location": {"location_type_raw": "x_location_type_raw"},
    "Artifact": {"name_raw": "title_raw"},
    "Temple": {"title_raw": "name_raw", "artifact_type_raw": "temple_type_raw"},
}

INVALID_PREDICATE_REWRITE_RULES = {
    "Held_At": "Occurred_At",
    "Occurred_At_Artifact": "Occurred_At",
    "Venerated_Deity": "Dedicated_To",
    "Venerated_Deity_In": "Dedicated_To",
    "Recorded_By": "Authored_By",
    "Responded_To": "Precedes",
}

PLAQUE_COUPLET_SOURCE_TYPES = {"Plaque_Couplet_Text", "Inscription_Text"}

PLAQUE_COUPLET_MARKERS = (
    "\u533e",  # 匾
    "\u984d",  # 額
    "\u989d",  # 额
    "\u806f",  # 聯
    "\u8054",  # 联
    "\u5c0d\u806f",  # 對聯
    "\u5bf9\u8054",  # 对联
    "\u6979\u806f",  # 楹聯
    "\u6979\u8054",  # 楹联
)

INSCRIPTION_MARKERS = (
    "\u7891",  # 碑
    "\u9298",  # 銘
    "\u94ed",  # 铭
)

AUTHORSHIP_PREDICATE_ALIASES = {
    "Written_By",
    "Inscribed_By",
    "Calligraphed_By",
    "Composed_By",
    "Penned_By",
    "Titled_By",
}

DONATION_PREDICATE_ALIASES = {
    "Donated_By",
    "Presented_By",
    "Offered_By",
}


def schema_contract_text() -> str:
    """Generate a compact, prompt-safe schema contract from local validator rules."""
    lines = [
        "You must obey this schema contract exactly.",
        "ENTITY_TYPES: " + ", ".join(sorted(ENTITY_TYPES)),
        "RELATION_PREDICATES_AND_ALLOWED_TYPES:",
    ]
    for predicate in sorted(RELATION_TYPE_RULES):
        subject_types, object_types = RELATION_TYPE_RULES[predicate]
        lines.append(
            f"- {predicate}: subject in {{{', '.join(sorted(subject_types))}}}; "
            f"object in {{{', '.join(sorted(object_types))}}}"
        )
    lines.extend(
        [
            "Rules:",
            "- Do not invent predicates outside RELATION_PREDICATES_AND_ALLOWED_TYPES.",
            "- If a fact cannot be represented by the allowed subject/object types, omit the relation rather than forcing an invalid one.",
            "- evidence_text must be a continuous exact substring of EXTRACTION_TEXT.",
            "- Every relation subject/object must refer to an entity mention that appears in entity_mentions.",
        ]
    )
    return "\n".join(lines)


def topic_contract_text(source_type: Optional[str]) -> str:
    """Return source-type-specific extraction rules without changing the schema."""
    if source_type not in PLAQUE_COUPLET_SOURCE_TYPES:
        return ""
    return "\n".join(
        [
            "SOURCE_TYPE_TOPIC_CONTRACT:",
            f"- This source_type is {source_type}; apply plaque/couplet/inscription rules inside the same schema.",
            "- Do not add new entity_type or predicate values for plaque/couplet material.",
            "- Plaques, couplets, inscriptions, tablets, and titled textual objects are Artifact entities; keep subtype words in raw_properties.artifact_type_raw.",
            "- Temples, halls, shrines, ancestral halls, palaces, monasteries, and named worship spaces are Temple entities when the text treats them as religious/cultic places. Keep subtype words in raw_properties.temple_type_raw.",
            "- Written_By, Inscribed_By, Calligraphed_By, Composed_By, Penned_By, and Titled_By must be represented as Authored_By with direction Artifact -> Person|Organization.",
            "- Donated_By, Presented_By, and Offered_By are not schema predicates. If evidence means sponsorship, use Sponsored_By with subject Artifact|Event and object Person|Organization. If evidence means dedication/offering to a deity/person, use Dedicated_To with subject Artifact|Event and object Deity|Person. If the meaning is ambiguous, omit the relation and keep only valid entities.",
            "- Do not extract action words such as jingxian, jinxian, tixie, shu, zhuan, li, or juan as Concept entities merely because they appear as verbs. Extract an Event only when the text states a concrete historical action with participants, time, or place.",
            "- Do not force temple-like names into Location or Artifact merely to satisfy older rules. Use Temple for religious/cultic places; use Location only for general geographic places and Organization only for institutional bodies.",
            "- Page, folio, edition, and editorial-note text may be recorded only when present in the input evidence; do not infer missing page_or_folio values.",
        ]
    )


def append_schema_contract_to_prompt(prompt: str, source_type: Optional[str] = None) -> str:
    if "SCHEMA_CONTRACT_BEGIN" in prompt:
        base = prompt
    else:
        base = (
            prompt.rstrip()
            + "\n\nSCHEMA_CONTRACT_BEGIN\n"
            + schema_contract_text()
            + "\nSCHEMA_CONTRACT_END\n"
        )
    topic_contract = topic_contract_text(source_type)
    if not topic_contract or "SOURCE_TYPE_TOPIC_CONTRACT_BEGIN" in base:
        return base
    return (
        base.rstrip()
        + "\n\nSOURCE_TYPE_TOPIC_CONTRACT_BEGIN\n"
        + topic_contract
        + "\nSOURCE_TYPE_TOPIC_CONTRACT_END\n"
    )


def guess_source_type(title: str, text: str) -> str:
    title_and_head = title + "\n" + text[:120]
    if any(marker in title_and_head for marker in PLAQUE_COUPLET_MARKERS):
        return "Plaque_Couplet_Text"
    if any(marker in title_and_head for marker in INSCRIPTION_MARKERS):
        return "Inscription_Text"
    if "\u8a69" in text[:80] or "\u8bd7" in text[:80]:
        return "Poem_Text"
    if "\u5716" in title or "\u753b" in title or "\u756b" in title:
        return "Painting_Record"
    if "\u5fd7" in title or "\u5377" in text[:80]:
        return "Gazetteer_Text"
    return "Other"
