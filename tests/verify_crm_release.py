"""Read-only release comparison; all generated files stay in a separate work root."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'src/04_unified_graph'))
from convert_to_ttl import EX, UM, SRC, read
from rdflib import Graph, Literal


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(paths):
    result = {}
    for path in paths:
        items = [path] if path.is_file() else []
        if path.is_dir():
            for directory, dirs, files in os.walk(path, followlinks=False):
                dirs[:] = [d for d in dirs if not (Path(directory)/d).is_symlink()]
                items.extend(Path(directory)/f for f in files if not (Path(directory)/f).is_symlink())
        for item in sorted(items):
            if item.is_file(): result[str(item.resolve())] = digest(item)
    return result


def main():
    ap = argparse.ArgumentParser()
    for name in ('package','ontology','root','output'):
        ap.add_argument('--'+name, required=True, type=Path)
    ap.add_argument('--protect', action='append', type=Path, default=[])
    a = ap.parse_args()
    package, out, root = a.package.resolve(), a.output.resolve(), a.root.resolve()
    protected = [package] + [p.resolve() for p in a.protect]
    if root not in out.parents or any(p == out or p in out.parents or out in p.parents for p in protected):
        raise ValueError('Output must be inside the work root and separate from protected inputs')
    before = snapshot(protected)
    out.mkdir(parents=True, exist_ok=True)
    (out/'protected_before.json').write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest = json.loads((package/'manifest.json').read_text(encoding='utf-8'))
    for entry in manifest['files']:
        path = package / entry['path']
        if digest(path) != entry['sha256'] or path.stat().st_size != entry['bytes']:
            raise ValueError('Manifest mismatch: '+entry['path'])
    entities = package/'data/unified/entities_unified.jsonl'
    relations = package/'data/unified/relations_unified.jsonl'
    config = REPO/'workspace/extraction/Schema/cidoc_crm_mapping.json'
    common = ['--root',str(root),'--entities',str(entities),'--relations',str(relations),'--config',str(config)]
    ttl = out/'unified_crm_graph.ttl'
    commands = [
        [sys.executable,str(REPO/'src/04_unified_graph/convert_to_ttl.py'),*common,'--output',str(ttl),'--reports',str(out/'conversion')],
        [sys.executable,str(REPO/'src/06_application/cidoc_interop.py'),*common,'--ttl',str(ttl),'--ontology',str(a.ontology),'--queries',str(package/'ontology/sparql_queries'),'--output',str(out/'interop')],
    ]
    for i, command in enumerate(commands):
        run = subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace',
                             env={**os.environ, 'PYTHONIOENCODING':'utf-8'})
        (out/('command_'+str(i)+'.json')).write_text(json.dumps({'args':command,'exit_code':run.returncode,'stdout':run.stdout,'stderr':run.stderr}, ensure_ascii=False, indent=2), encoding='utf-8')
        if run.returncode: raise RuntimeError('Command failed; see command_'+str(i)+'.json')
    g = Graph().parse(ttl, format='turtle')
    release = Graph().parse(package/'ontology/unified_crm_graph.ttl', format='turtle')
    missing, extra = set(release)-set(g), set(g)-set(release)
    traces = read(out/'conversion/relation_crm_trace.jsonl')
    modes = defaultdict(Counter)
    categories = Counter()
    for trace in traces:
        modes[trace['predicate']][trace['mode']] += 1
        mode = trace['mode']
        categories['crm_direct' if mode in ('direct','direct_reverse') else 'crm_conditional' if mode in ('auxiliary','combined') else mode] += 1
    records = read(relations)
    for r in records:
        if r.get('negation_flag'):
            assert (EX[r['relation_id']],EX.negationFlag,Literal(True)) in g
            assert (UM[r['subject_unified_id']],EX[r['predicate']],UM[r['object_unified_id']]) not in g
        else:
            assert (UM[r['subject_unified_id']],EX[r['predicate']],UM[r['object_unified_id']]) in g
        assert (EX[r['relation_id']],EX.hasSource,SRC[r['source_id']]) in g
        if r.get('evidence_text'): assert (EX[r['relation_id']],EX.evidence,Literal(r['evidence_text'])) in g
    assert len(traces)==len(records) and {t['relation_id'] for t in traces}=={r['relation_id'] for r in records}
    after = snapshot(protected)
    report = {
        'passes':not missing and not extra and before==after,
        'release_graph_equal':not missing and not extra,
        'missing_triples':len(missing),'extra_triples':len(extra),
        'graph_triples':len(g),'source_relation_assertions_checked':len(records),
        'manifest_entries_verified':len(manifest['files']),
        'protected_files_unchanged':before==after,'protected_files_count':len(before),
        'category_counts':dict(categories),'predicate_modes':dict(modes),
        'input_fingerprints':{str(p):digest(p) for p in (entities,relations,config,a.ontology,package/'ontology/unified_crm_graph.ttl')},
        'implementation_fingerprints':{str(p.relative_to(REPO)):digest(p) for p in (REPO/'src/04_unified_graph/convert_to_ttl.py',REPO/'src/04_unified_graph/validate_crm.py',REPO/'src/06_application/cidoc_interop.py')},
        'scope':'Structural mapping/profile and graph equality, not historical correctness or disambiguation accuracy.'}
    (out/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    if not report['passes']: raise SystemExit(1)


if __name__ == '__main__':
    main()
