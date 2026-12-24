# -*- coding: utf-8 -*-
import importlib.util,json,sys
from pathlib import Path
repo=Path(__file__).resolve().parents[1];spec=importlib.util.spec_from_file_location('converter',repo/'src/04_unified_graph/convert_to_ttl.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
config={'entity_rules':{x:{} for x in m.CLASSES},'relation_rules':{x:{'rule_id':'CRM713_'+x} for x in m.PREDS}}
def fixture(pred,st,ot,sname='subject',oname='object',evidence='explicit relation',sp=None,op=None,extra=None):
 es=[{'entities_unified_id':'S','entity_type':st,'primary_name':sname,'unified_properties':sp or {}},{'entities_unified_id':'O','entity_type':ot,'primary_name':oname,'unified_properties':op or {}}];rs=[{'relation_id':'TEST','predicate':pred,'subject_unified_id':'S','object_unified_id':'O','source_id':'SOURCE','evidence_text':evidence}]
 if extra:es+=extra[0];rs+=extra[1]
 gg,_,tt,_,_=m.build(es,rs,config);return gg,tt[0]
checks={}
def check(name,ok):assert ok,name;checks[name]=True
g,t=fixture('Affiliated_With','Organization','Organization');check('membership_direction',t['crm_triples'][0]==[str(m.UM.O),str(m.CRM.P107_has_current_or_former_member),str(m.UM.S)])
g,t=fixture('Participated_In','Deity','Event');check('deity_not_actor',not t['crm_triples'])
g,t=fixture('Commissioned_By','Event','Person','委托营建','皇帝');check('commissioner_need_not_execute_personally',bool(t['crm_triples']))
g,t=fixture('Commissioned_By','Artifact','Person','匾','皇帝','奉命刻立',{'artifact_type':'匾'});check('commissioned_object_uses_production',any('P108_' in x[1] for x in t['crm_triples']))
g,t=fixture('Sponsored_By','Artifact','Person','匾','某人','下款某人',{'artifact_type':'匾'});check('signature_not_funding',not t['crm_triples'])
g,t=fixture('Occurred_At','Event','Artifact','典礼','船','典礼在船上',op={'artifact_type':'船'});check('physical_venue_P8',any('P8_' in x[1] for x in t['crm_triples']))
g,t=fixture('Recorded_In','Person','Artifact','张某','府志','府志记载张某',op={'artifact_type':'志書'});check('document_direction_P70',any('P70_' in x[1] and x[2]==str(m.UM.S) for x in t['crm_triples']))
g,t=fixture('Precedes','Time','Time','1900年','1901年');check('time_expression_interval',any('P183_' in x[1] and '/aux/' in x[0] and '/aux/' in x[2] for x in t['crm_triples']))
g,t=fixture('Precedes','Event','Event','A','B','A和B');check('narrative_order_not_temporal_proof',not t['crm_triples'])
g,t=fixture('Based_In','Person','Location','某人','泉州','自泉州迁居鹿港');check('migration_origin_not_residence',not t['crm_triples'])
g,t=fixture('Has_Function','Organization','Concept');check('organization_not_physical_thing',not t['crm_triples'])
g,t=fixture('Awarded_To','Event','Person','拟加封','某人','拟加封某人');check('planned_assignment_not_completed',not t['crm_triples'])
g,t=fixture('Depicts','Artifact','Deity','妈祖图','妈祖','绘妈祖',{'artifact_type':'图像'});check('visual_content_P138',any('P138_' in x[1] for x in t['crm_triples']))
g,t=fixture('Has_Function','Artifact','Concept','箱','储存','此箱用作储存',{'artifact_type':'木箱'});check('actual_use_P101',any('P101_' in x[1] for x in t['crm_triples']))
g,t=fixture('Enshrined_At','Deity','Temple','妈祖','某宫','奉安妈祖');check('enshrined_deity_not_physicalized',not t['crm_triples'])
g,t=fixture('Commissioned_By','Artifact','Person','匾','皇帝','拟请制造匾额',{'artifact_type':'匾'});check('requested_production_not_completed',not t['crm_triples'])
g,t=fixture('Issued_By','HonorificTitle','Person','天后','皇帝','皇帝颁授天后');check('unknown_recipient_no_invented_assignment',any('P16_' in x[1] for x in t['crm_triples']) and not any('P140_' in x[1] for x in t['crm_triples']))
extra=([{'entities_unified_id':'R','entity_type':'Deity','primary_name':'妈祖'}],[{'relation_id':'AWARD','predicate':'Awarded_To','subject_unified_id':'S','object_unified_id':'R','source_id':'SOURCE','evidence_text':'皇帝赐封妈祖天后'}])
g,t=fixture('Issued_By','HonorificTitle','Person','天后','皇帝','皇帝赐封妈祖天后',extra=extra);check('recipient_completed_from_same_source',any('P140_' in x[1] and x[2]==str(m.UM.R) for x in t['crm_triples']))
# 否定陈述：仅保留带 ex:negationFlag true 的本地断言节点，不输出肯定式直接边或肯定式 CRM 边
es_neg=[{'entities_unified_id':'E1','entity_type':'Event','primary_name':'祭典','unified_properties':{}},{'entities_unified_id':'L1','entity_type':'Location','primary_name':'大內','unified_properties':{}}]
rs_neg=[{'relation_id':'RNEG','predicate':'Occurred_At','subject_unified_id':'E1','object_unified_id':'L1','source_id':'SOURCE','evidence_text':'大內向未供奉','negation_flag':True}]
g_neg,_,t_neg,_,_=m.build(es_neg,rs_neg,config)
check('negated_assertion_no_affirmative_edge', t_neg[0]['mode']=='local_extension' and not t_neg[0]['crm_triples'] and (m.UM.E1, m.EX.Occurred_At, m.UM.L1) not in g_neg and any(o.toPython() is True for o in g_neg.objects(m.EX.RNEG, m.EX.negationFlag)))
print(json.dumps({'passes':True,'cases':len(checks),'checks':checks},ensure_ascii=False))
