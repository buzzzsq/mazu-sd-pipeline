"""Official version term, subclass, domain/range, semantic/provenance checks."""
import argparse,json
from collections import defaultdict,Counter
from pathlib import Path
from rdflib import Graph,RDF,RDFS,URIRef,Literal
from rdflib.namespace import XSD,OWL
from convert_to_ttl import CRM,EX,UM,SRC

def validate(g,ontology):
 version_ok=(URIRef(str(CRM)),OWL.versionIRI,URIRef(str(CRM)+'7.1.3/')) in ontology
 declared=set(ontology.subjects());parents=defaultdict(set)
 for s,p,o in ontology.triples((None,RDFS.subClassOf,None)):parents[s].add(o)
 def supers(t):
  todo=list(t);out=set(t)
  while todo:
   for a in parents[todo.pop()]:
    if a not in out:out.add(a);todo.append(a)
  return out
 types=defaultdict(set)
 for s,p,o in g.triples((None,RDF.type,None)):types[s].add(o)
 closure={s:supers(ts) for s,ts in types.items()}
 unknown=[];violations=[];explicit=Counter();counts=Counter();inferred={s:set(ts) for s,ts in closure.items()}
 for s,p,o in g:
  for n in (s,p,o):
   if isinstance(n,URIRef) and str(n).startswith(str(CRM)) and n not in declared:unknown.append({'subject':str(s),'predicate':str(p),'term':str(n)})
  if str(p).startswith(str(CRM)):
   counts[str(p)]+=1
   for side,node,constraint in [('domain',s,RDFS.domain),('range',o,RDFS.range)]:
    for required in ontology.objects(p,constraint):
     if required==RDFS.Literal:
      ok=isinstance(node,Literal)
     else:
      ok=required in closure.get(node,set())
      if required not in types.get(node,set()):explicit[side+'_not_explicit']+=1
      inferred.setdefault(node,set()).update(supers({required}))
     if not ok:violations.append({'subject':str(s),'property':str(p),'object':str(o),'side':side,'required_class':str(required),'known_classes':sorted(map(str,closure.get(node,set())))})
 semantic=[]
 if not version_ok:semantic.append({'rule':'ontology_version','subject':str(CRM),'message':'Expected official CRM 7.1.3 versionIRI'})
 def bad(rule,s,message):semantic.append({'rule':rule,'subject':str(s),'message':message})
 for s,p,o in g.triples((None,CRM.P107_has_current_or_former_member,None)):
  if CRM.E74_Group not in closure.get(s,set()) or CRM.E39_Actor not in closure.get(o,set()):bad('member_direction',s,'Group -> Actor required')
 for s,p,o in g.triples((None,CRM.P67_refers_to,None)):
  if CRM.E89_Propositional_Object not in closure.get(s,set()):bad('content_reference',s,'P67 subject must be propositional content')
 for s,p,o in g.triples((None,CRM.P94_has_created,None)):
  if CRM.E28_Conceptual_Object not in closure.get(o,set()):bad('intellectual_creation',s,'Physical carrier cannot be P94 output')
 for p in (CRM.P81_ongoing_throughout,CRM.P82_at_some_time_within,CRM.P82a_begin_of_the_begin,CRM.P82b_end_of_the_end):
  for s,_,o in g.triples((None,p,None)):
   if not isinstance(o,Literal) or o.datatype not in (XSD.gYear,XSD.date,XSD.dateTime):bad('time_primitive_profile',s,'Must preserve explicit time datatype and grain; plain integer rejected')
 for n in set(g.subjects()):
  if '/aux/' in str(n):
   for prop in (EX.generatedByRule,EX.hasSource,EX.supportedByRelation,EX.evidence):
    if not any(g.objects(n,prop)):bad('aux_provenance',n,'Missing '+str(prop))
 # Export-profile shapes check actual structure, without adding inferred types.
 for n in set(g.subjects(RDF.type,CRM.E13_Attribute_Assignment)):
  if '/aux/' in str(n):
   for prop in (CRM.P140_assigned_attribute_to,CRM.P141_assigned,CRM.P177_assigned_property_of_type):
    if not any(g.objects(n,prop)):bad('assignment_shape',n,'Missing '+str(prop))
 for n in set(g.subjects(RDF.type,CRM.E65_Creation)):
  if '/aux/' in str(n):
   # An attested creation date/output does not imply a known creator.
   for prop in (CRM.P94_has_created,):
    if not any(g.objects(n,prop)):bad('creation_shape',n,'Missing '+str(prop))
 for n in set(g.subjects(RDF.type,CRM['E52_Time-Span'])):
  if '/aux/' in str(n):
   expressions=list(g.objects(n,EX.timeExpression))
   if len(expressions)!=1 or CRM.E41_Appellation not in closure.get(expressions[0],set()):bad('timespan_expression_shape',n,'One separate E41 time expression required')
 inferred_violations=0
 for s,p,o in g:
  if str(p).startswith(str(CRM)):
   for node,prop in [(s,RDFS.domain),(o,RDFS.range)]:
    for req in ontology.objects(p,prop):
     if req!=RDFS.Literal and req not in inferred.get(node,set()):inferred_violations+=1
 return {'ontology_triples':len(ontology),'graph_triples':len(g),'unknown_crm_terms':unknown,'domain_range_violations_using_declared_type_subclass_closure':violations,'explicit_type_summary':dict(explicit),'after_domain_range_inference_violation_count':inferred_violations,'after_inference_note':'Domain/range inference adds required types; zero after inference is not a validation result. Validation uses declared class subclass closure before property inference.','semantic_profile_violations':semantic,'crm_property_counts':dict(counts),'passes_implemented_profile':not unknown and not violations and not semantic,'scope':'Implemented version/declaration, official class closure domain/range and listed semantic/provenance constraints only. Not all historical semantics, not full CRM conformance.'}
def main():
 ap=argparse.ArgumentParser();ap.add_argument('--ttl',required=True,type=Path);ap.add_argument('--ontology',required=True,type=Path);ap.add_argument('--output',required=True,type=Path);a=ap.parse_args();g=Graph().parse(a.ttl,format='turtle');o=Graph().parse(a.ontology,format='xml');report=validate(g,o);a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');print({k:v if not isinstance(v,(dict,list)) else len(v) for k,v in report.items()});
 if not report['passes_implemented_profile']:raise SystemExit(1)
if __name__=='__main__':main()
