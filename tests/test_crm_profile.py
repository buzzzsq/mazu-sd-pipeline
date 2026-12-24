"""Branch and rejection checks independent of the formal dataset."""
import copy
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'src/04_unified_graph'))
sys.path.insert(0, str(REPO / 'src/06_application'))
import convert_to_ttl as m
from validate_crm import validate
from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import OWL

CONFIG = json.loads((REPO / 'workspace/extraction/Schema/cidoc_crm_mapping.json').read_text(encoding='utf-8'))


def entity(id, kind, name, properties=None):
    return dict(entities_unified_id=id, entity_type=kind, primary_name=name,
                unified_properties=properties or {})


def relation(predicate, evidence='explicit relation'):
    return dict(relation_id='TEST', predicate=predicate, subject_unified_id='S',
                object_unified_id='O', source_id='SOURCE', evidence_text=evidence)


def run_case(predicate, st, ot, sn='subject', on='object', evidence='explicit relation', sp=None, op=None):
    return m.build([entity('S', st, sn, sp), entity('O', ot, on, op)],
                   [relation(predicate, evidence)], CONFIG)


class ProfileTests(unittest.TestCase):
    def test_every_predicate_has_a_local_fallback_and_provenance(self):
        for predicate in sorted(m.PREDS):
            with self.subTest(predicate=predicate):
                g, stats, trace, aux, limits = run_case(predicate, 'Deity', 'Deity')
                self.assertEqual(trace[0]['mode'], 'local_extension')
                self.assertEqual(trace[0]['semantic_scope'], 'none')
                self.assertTrue(trace[0]['local_assertion_retained'])
                self.assertIn((m.UM.S, m.EX[predicate], m.UM.O), g)
                self.assertIn((m.EX.TEST, m.EX.hasSource, m.SRC.SOURCE), g)
                self.assertIn((m.EX.TEST, m.EX.evidence, Literal('explicit relation')), g)
                self.assertEqual(len(limits), 1)
                self.assertEqual(sum(stats['category_counts'].values()), 1)
                self.assertEqual(stats['predicates_with_crm_expression'], 0)

    def test_supported_branches(self):
        # Each expected property must occur in the assertion's CRM trace.
        cases = [
            ('Occurred_At','Event','Location','礼','泉州','礼在泉州',None,None,'P7_took_place_at'),
            ('Occurred_At','Event','Temple','礼','天后宫','礼在宫中',None,None,'P7_took_place_at'),
            ('Occurred_At','Event','Artifact','礼','船','在船上',None,{'artifact_type':'船'},'P8_took_place_on_or_within'),
            ('Located_In','Location','Location','甲','乙','甲属乙',None,None,'P89_falls_within'),
            ('Located_In','Temple','Temple','甲宫','乙宫','甲位于乙',None,None,'P89_falls_within'),
            ('Located_In','Artifact','Location','箱','泉州','箱在泉州',{'artifact_type':'木箱'},None,'P53_has_former_or_current_location'),
            ('Located_In','Organization','Location','会','泉州','会址在泉州',None,None,'P74_has_current_or_former_residence'),
            ('Occurred_On','Event','Time','礼','1900年','礼于1900年',None,None,'P4_has_time-span'),
            ('Occurred_On','Artifact','Time','碑','1900年','1900年刻立碑',{'artifact_type':'碑'},None,'P108_has_produced'),
            ('Participated_In','Person','Event','甲','礼','甲参与礼',None,None,'P11_had_participant'),
            ('Participated_In','Temple','Event','宫','礼','庙方参与礼',None,None,'P11_had_participant'),
            ('Affiliated_With','Person','Organization','甲','会','甲属会',None,None,'P107_has_current_or_former_member'),
            ('Affiliated_With','Person','Temple','甲','宫','甲为庙方董事',None,None,'P107_has_current_or_former_member'),
            ('Affiliated_With','Person','Location','甲','泉州','甲居泉州',None,None,'P74_has_current_or_former_residence'),
            ('Based_In','Organization','Temple','会','宫','会址在宫中',None,None,'P74_has_current_or_former_residence'),
            ('Recorded_In','Person','Artifact','甲','府志','府志记载甲',None,{'artifact_type':'志書'},'P70_documents'),
            ('Recorded_In','Person','Artifact','甲','诗集','诗集载甲',None,{'artifact_type':'詩集'},'P67_refers_to'),
            ('Authored_By','Artifact','Person','碑','甲','甲撰碑文',{'artifact_type':'碑'},None,'P94_has_created'),
            ('Commissioned_By','Temple','Person','宫','甲','甲命建宫',None,None,'P108_has_produced'),
            ('Sponsored_By','Artifact','Person','碑','甲','甲捐资重修碑',{'artifact_type':'碑'},None,'P31_has_modified'),
            ('Issued_By','HonorificTitle','Person','天后','帝','帝颁天后',None,None,'P16_used_specific_object'),
            ('Issued_By','Artifact','Person','诏','帝','帝颁诏',{'artifact_type':'詔敕'},None,'P16_used_specific_object'),
            ('Awarded_To','HonorificTitle','Deity','天后','妈祖','赐封妈祖天后',None,None,'P141_assigned'),
            ('Awarded_To','HonorificTitle','Deity','天后','妈祖','妈祖称天后',None,None,'P2_has_type'),
            ('Awarded_To','Event','Deity','加封天后','妈祖','加封妈祖',None,None,'P140_assigned_attribute_to'),
            ('Precedes','Time','Time','1900年','1901年','1900年先于1901年',None,None,'P183_ends_before_the_start_of'),
            ('Precedes','Event','Event','甲','乙','甲毕乙开始',None,None,'P182_ends_before_or_with_the_start_of'),
            ('Precedes','Event','Event','甲','乙','甲先开始乙',None,None,'P176_starts_before_the_start_of'),
            ('Passed_Through','Person','Temple','甲','宫','甲经过宫',None,None,'P25_moved'),
            ('Passed_Through','Organization','Location','会','泉州','会经过泉州',None,None,'P11_had_participant'),
            ('Passed_Through','Event','Location','巡游','泉州','巡游经过泉州',None,None,'P7_took_place_at'),
            ('Enshrined_At','Artifact','Temple','神像','宫','神像供于宫',{'artifact_type':'神像'},None,'P53_has_former_or_current_location'),
            ('Has_Divine_Function','Deity','Concept','妈祖','海神','妈祖是海神',None,None,'P2_has_type'),
            ('Has_Function','Artifact','Concept','箱','储存','箱用作储存',{'artifact_type':'木箱'},None,'P101_had_as_general_use'),
            ('Has_Function','Artifact','Concept','箱','储存','箱拟作储存',{'artifact_type':'木箱'},None,'P103_was_intended_for'),
            ('Depicts','Artifact','Deity','图','妈祖','绘妈祖',{'artifact_type':'图像'},None,'P138_represents'),
            ('Depicts','Artifact','Deity','像','妈祖','塑像描绘妈祖',{'artifact_type':'神像'},None,'P62_depicts'),
        ]
        for case in cases:
            with self.subTest(predicate=case[0], property=case[-1], st=case[1], ot=case[2]):
                g, stats, trace, aux, limits = run_case(*case[:-1])
                self.assertTrue(any(t[1] == str(m.CRM[case[-1]]) for t in trace[0]['crm_triples']))
                self.assertIn((m.UM.S, m.EX[case[0]], m.UM.O), g)

    def test_conflicting_years_cannot_be_overridden_by_narrative(self):
        _, _, trace, _, _ = run_case('Precedes','Time','Time','1901年','1900年','1901年后1900年')
        self.assertFalse(trace[0]['crm_triples'])
        self.assertIn('source_precedence_conflicts_or_same_year', trace[0]['flags'])

    def test_profile_and_coverage_are_checked(self):
        for mutation in ('version', 'profile', 'duplicate', 'missing'):
            conf = copy.deepcopy(CONFIG)
            if mutation == 'version': conf['schema']['target_crm_version'] = '7.2'
            elif mutation == 'profile': conf['schema']['implementation_profile'] = 'other'
            elif mutation == 'duplicate': conf['relation_mapping']['mappings'].append(conf['relation_mapping']['mappings'][0])
            else: conf['entity_type_mapping']['mappings'].pop()
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                m.build([], [], conf)

    def test_dangling_indexed_relation_rejected_before_lookup(self):
        for predicate in ('Occurred_On','Awarded_To'):
            with self.subTest(predicate=predicate), self.assertRaisesRegex(ValueError, 'Dangling endpoint TEST'):
                m.build([], [relation(predicate)], CONFIG)

    def test_ontology_version_and_unknown_object_terms(self):
        ontology = Graph()
        ontology.add((URIRef(str(m.CRM)), OWL.versionIRI, URIRef(str(m.CRM)+'7.1.3/')))
        g = Graph()
        self.assertTrue(validate(g, ontology)['passes_implemented_profile'])
        self.assertFalse(validate(g, Graph())['passes_implemented_profile'])
        g.add((m.EX.TEST, m.EX.crmProperty, m.CRM.Nonexistent))
        self.assertFalse(validate(g, ontology)['passes_implemented_profile'])

    def test_creation_output_does_not_require_inventing_an_author(self):
        ontology = Graph()
        ontology.add((URIRef(str(m.CRM)), OWL.versionIRI, URIRef(str(m.CRM)+'7.1.3/')))
        ontology.add((m.CRM.E65_Creation, RDFS.label, Literal('Creation')))
        ontology.add((m.CRM.P94_has_created, RDFS.label, Literal('has created')))
        g = Graph()
        n = m.UM['aux/TEST/creation']
        g.add((n,RDF.type,m.CRM.E65_Creation))
        g.add((n,m.CRM.P94_has_created,m.UM.WORK))
        g.add((m.UM.WORK,RDF.type,m.CRM.E28_Conceptual_Object))
        ontology.add((m.CRM.E28_Conceptual_Object,RDFS.label,Literal('Conceptual Object')))
        for prop in (m.EX.generatedByRule,m.EX.hasSource,m.EX.supportedByRelation,m.EX.evidence):
            g.add((n,prop,Literal('source-supported')))
        self.assertTrue(validate(g,ontology)['passes_implemented_profile'])

    def test_empty_input(self):
        g, stats, trace, aux, limits = m.build([], [], CONFIG)
        self.assertEqual(stats['entity_specific_crm_class_coverage'], 0)
        self.assertEqual(stats['source_relation_crm_coverage'], 0)

    def test_query_unbound_value_is_preserved(self):
        sys.path.insert(0, str(REPO / "src/06_application"))
        from cidoc_interop import query_rows

        graph = Graph()
        rows = query_rows(graph, "SELECT ?x ?y WHERE { VALUES ?x { 0 } OPTIONAL { ?x <urn:absent> ?y } }")
        self.assertEqual(rows, [{"x": "0", "y": None}])
        with self.assertRaises(ValueError):
            query_rows(graph, "ASK { ?s ?p ?o }")

    def test_rdf_lib_paper_query_keeps_label_matches(self):
        sys.path.insert(0, str(REPO / "src/06_application"))
        from cidoc_interop import query_rows

        graph = Graph().parse(
            data='<urn:undated> <urn:label> "宋" . <urn:dated> <urn:label> "封" ; <urn:date> 1100 .',
            format="turtle",
        )
        rows = query_rows(graph, """SELECT DISTINCT ?x ?label ?tyear WHERE {
            ?x <urn:label> ?label .
            { ?x <urn:date> ?year . FILTER(?year < 1279) BIND(STR(?year) AS ?tyear) }
            UNION { FILTER(CONTAINS(STR(?label), "宋")) BIND("" AS ?tyear) }
        }""")
        self.assertCountEqual(rows, [{"x": "urn:dated", "label": "封", "tyear": "1100"},
                                {"x": "urn:undated", "label": "宋", "tyear": ""}])


if __name__ == '__main__':
    unittest.main()
