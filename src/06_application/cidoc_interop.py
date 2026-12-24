"""Reproduce the paper's CIDOC CRM validation and SPARQL results."""
import argparse
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache
from rdflib.plugins.sparql import CUSTOM_EVALS
import hashlib
import json
from pathlib import Path
import sys

import rdflib
from rdflib import Graph

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "04_unified_graph"))
from convert_to_ttl import UM, build, read
from validate_crm import validate


@contextmanager
def selective_bgp(graph):
    """Use selective triple lookups inside each RDFLib basic graph pattern join."""
    @lru_cache(maxsize=180000)
    def cardinality(pattern):
        return sum(1 for _ in graph.triples(pattern))

    def join(context, patterns):
        if not patterns:
            yield context.solution()
            return
        bound = [tuple(context[node] for node in pattern) for pattern in patterns]
        position = min(range(len(patterns)), key=lambda i: cardinality(bound[i]))
        terms = patterns[position]
        rest = patterns[:position] + patterns[position + 1:]
        for matched in graph.triples(bound[position]):
            branch = context.push()
            for term, value in zip(terms, matched):
                existing = branch[term]
                if existing is None:
                    branch[term] = value
                elif existing != value:
                    break
            else:
                yield from join(branch, rest)

    def evaluate(context, part):
        if part.name != "BGP" or context.graph is not graph:
            raise NotImplementedError()
        return join(context, part.triples)

    key = "mazu_selective_bgp"
    previous = CUSTOM_EVALS.get(key)
    CUSTOM_EVALS[key] = evaluate
    try:
        yield
    finally:
        if previous is None:
            del CUSTOM_EVALS[key]
        else:
            CUSTOM_EVALS[key] = previous


def query_rows(graph, query):
    result = graph.query(query)
    if result.type != "SELECT":
        raise ValueError("Interop queries must use SELECT")
    variables = [str(var) for var in result.vars]
    rows = [
        {var: str(value) if value is not None else None
         for var, value in zip(variables, row)}
        for row in result
    ]
    return sorted(rows, key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True))


def write_json(path, record):
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def q1_participation(rows, entities, relations):
    """Count source relations for the returned pairs and for all returned events."""
    pairs = {(row["e"], row["p"]) for row in rows}
    events = {event for event, _ in pairs}
    types = {row.get("entities_unified_id", row.get("unified_id")): row["entity_type"]
             for row in entities}
    by_type = Counter()
    matching = 0
    for relation in relations:
        if relation["predicate"] != "Participated_In":
            continue
        event = str(UM[relation["object_unified_id"]])
        if event in events:
            participant = relation["subject_unified_id"]
            by_type[types[participant]] += 1
            matching += (event, str(UM[participant])) in pairs
    return {
        "distinct_event_person_pairs": len(pairs),
        "source_relations_for_returned_pairs": matching,
        "all_source_participation_relations": sum(by_type.values()),
        "all_source_participation_by_type": dict(sorted(by_type.items())),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="work root for outputs")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--package", type=Path, help="extracted release package (read only)")
    parser.add_argument("--ontology", type=Path, help="official CRM 7.1.3 RDF/XML for constraints")
    inputs = {
        "entities": "data/unified/entities_unified.jsonl",
        "relations": "data/unified/relations_unified.jsonl",
        "config": "ontology/cidoc_crm_mapping.json",
        "ttl": "ontology/unified_crm_graph.ttl",
        "queries": "ontology/sparql_queries",
    }
    for name in inputs:
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    root, out = args.root.resolve(), args.output.resolve()
    if root not in out.parents:
        parser.error("Output must stay within the explicit work root")
    if args.package:
        package = args.package.resolve()
        if any(getattr(args, name) is not None for name in inputs):
            parser.error("--package supplies --entities, --relations, --config, --ttl and --queries")
        if out == package or package in out.parents or out in package.parents:
            parser.error("Output must be separate from the release package")
        for name, relative in inputs.items():
            setattr(args, name, package / relative)
    elif not all(getattr(args, name) is not None for name in (*inputs, "ontology")):
        parser.error("Supply --package or all explicit graph, input, query and ontology paths")

    paths = sorted(args.queries.glob("*.rq"))
    if not paths:
        parser.error("No SPARQL .rq files found")

    graph = Graph().parse(args.ttl, format="turtle")
    entities, relations = read(args.entities), read(args.relations)
    config = json.loads(args.config.read_text(encoding="utf-8"))
    reference, stats, _, _, _ = build(entities, relations, config)
    if len(graph) != len(reference) or any(triple not in graph for triple in reference):
        raise ValueError("TTL differs from the graph rebuilt from the sources and configuration")
    del reference

    out.mkdir(parents=True, exist_ok=True)
    stats["entity_type_counts"] = dict(sorted(Counter(row["entity_type"] for row in entities).items()))
    write_json(out / "coverage_report.json", stats)

    constraints = None
    if args.ontology:
        ontology = Graph().parse(args.ontology, format="xml")
        constraints = validate(graph, ontology)
        write_json(out / "constraints.json", constraints)
        if not constraints["passes_implemented_profile"]:
            return 1

    queries = {}
    all_events = set()
    for path in paths:
        query_bytes = path.read_bytes()
        with selective_bgp(graph):
            rows = query_rows(graph, query_bytes.decode("utf-8-sig"))
        events = {row.get("ev", row.get("e")) for row in rows} - {None}
        all_events.update(events)
        query = {
            "rows": len(rows),
            "distinct_events": len(events),
            "query_sha256": hashlib.sha256(query_bytes).hexdigest(),
        }
        if path.stem == "Q1_event_person":
            query.update(q1_participation(rows, entities, relations))
        queries[path.stem] = query
        write_json(out / (path.stem + ".json"), rows)
        print(f"{path.stem}: {len(rows)} rows, {len(events)} events", flush=True)

    summary = {
        "crm_version": "7.1.3",
        "source_graph_matches_ttl": True,
        "graph_sha256": hashlib.sha256(args.ttl.read_bytes()).hexdigest(),
        "passes_implemented_constraints": constraints["passes_implemented_profile"] if constraints else None,
        "query_engine": "RDFLib",
        "query_engine_version": rdflib.__version__,
        "queries": queries,
        "total_rows": sum(query["rows"] for query in queries.values()),
        "distinct_events": len(all_events),
        "scope": constraints["scope"] if constraints else "Graph equality and SPARQL validation.",
        "coverage_is_not_semantic_correctness": True,
    }
    write_json(out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
