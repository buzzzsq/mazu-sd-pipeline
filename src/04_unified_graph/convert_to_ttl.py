"""CIDOC CRM 7.1.3 export with completed endpoint branches and explicit fallbacks.
All paths required; original assertions are retained; no core data mutation.
"""
import argparse,json,re,hashlib
from pathlib import Path
from collections import Counter
from rdflib import Graph,Namespace,URIRef,Literal,RDF,RDFS
from rdflib.namespace import XSD
CRM=Namespace('http://www.cidoc-crm.org/cidoc-crm/');EX=Namespace('http://mazu-sd.org/extension/');UM=Namespace('http://mazu-sd.org/resource/');SRC=Namespace('http://mazu-sd.org/source/')
CLASSES={'Person':'E21_Person','Organization':'E74_Group','Location':'E53_Place','Event':'E5_Event','Time':'E41_Appellation','Artifact':None,'Deity':None,'Temple':None,'HonorificTitle':'E55_Type','Concept':'E28_Conceptual_Object'}
PREDS={'Occurred_At','Occurred_On','Located_In','Precedes','Participated_In','Affiliated_With','Based_In','Authored_By','Commissioned_By','Sponsored_By','Awarded_To','Issued_By','Dedicated_To','Venerated_In','Enshrined_At','Split_From','Accompanied_By','Has_Divine_Function','Recorded_In','Depicts','Has_Function','Passed_Through','Apotheosized_As'}
TEXT_END=re.compile(r'(記|记|文|聯|联|詩|诗|志|誌|集|錄|录|書|书|疏|奏|序|銘|铭|誄|诔|制|詔|诏|稿|詞|词|賦|赋|敕|題|题)(?:[》」\s\d卷篇上下中一二三四五六七八九十]+)?$')
PHYSICAL=re.compile(r'(石碑|碑石|石刻|銅|铜|神像|塑像|雕像|畫像|画像|匾額|匾额|牌匾|匾|碑|香爐|香炉|器|船|畫|画)$')
TEXT_CUE=re.compile(r'撰|纂|著|作者|所書|所书|詩|诗|聯|联|碑文|碑記|碑记|載|载|記載|记载|記述|记述|文章|匾|書|书|銘|铭|敕|詔|诏|奏|疏')
def read(p):return [json.loads(s) for s in Path(p).read_text(encoding='utf-8-sig').splitlines() if s.strip()]
def uid(e):return e.get('unified_id',e.get('entities_unified_id'))
def local_name(e):return re.sub(r'[《》\s]','',e.get('primary_name',''))
TEXT_KINDS=set('書籍 书籍 文獻 文献 志書 志书 書 书 檔案 文書 祭文 詩集 典籍 文集 方志 史書 志 御書 疏 彙編 彙编 匯編 奏摺 文章 memorial 文 題本 年册 錄 錄副 奏疏 奏片 記 集 縣誌 紀事 報紙 文史資料 文史资料 著作 諭旨 志略 edict 匾文 纪略 清單 清檔 日記 碑志 叢書 丛书 文獻通考 叢刊 詔敕 尺寸單 敕 宗譜 呈稿 經 篇 稿 通誌 殊批諭旨 册敕 圖說 刊本 圖志 片 詩文 報單 編 錄檔 報導 族譜 璽文 辭典 传奇 詩文集 題識 上款'.split())
PHYSICAL_KINDS=set('匾额 匾額 匾 牌匾 plaque 扁額 扁额 門額 门额 横额 额 御匾 門匾 石額 石刻門額 坊额 木匾 楹额 廟額 牌樓額 石刻额 石碑 碑 神像 香 船 海船 舟 供器 神牌 木箱 箱 石刻 印章 銅鐘 石鼓 關防 幡 法器 木匣 發報箱 珠幡 神位 聯板 神主牌 圆筒 印璽 石狮 磚陶壁塑 照片 像'.split())
TEXTUAL_CARRIERS=set('匾额 匾額 匾 牌匾 plaque 扁額 扁额 門額 门额 横额 额 御匾 門匾 石額 石刻門額 坊额 木匾 楹额 廟額 牌樓額 石刻额 石碑 碑 石刻 聯板'.split())
def artifact_kind(e):
 v=(e.get('unified_properties') or {}).get('artifact_type')
 return str(v).strip() if isinstance(v,str) else ''
def classify_artifact(e):
 kind=artifact_kind(e)
 if kind in PHYSICAL_KINDS:return 'E22_Human-Made_Object'
 if kind in TEXT_KINDS:return 'E73_Information_Object'
 n=local_name(e)
 if TEXT_END.search(n):return 'E73_Information_Object'
 if PHYSICAL.search(n):return 'E22_Human-Made_Object'
 return None

def normalized_title(v):
 return re.sub(r'[\s“”「」《》,，、。.]','',v)
def title_supported(title,evidence):
 t=normalized_title(title);ev=normalized_title(evidence)
 return bool(t and t in ev and not re.search(r'封號$|封号$',t))
def conferral_supported(title,evidence):
 # A title already borne before "封" must not become this event's assigned value.
 if not title_supported(title,evidence):return False
 t=normalized_title(title);ev=normalized_title(evidence);pos=ev.find(t)
 prefix=ev[:pos]
 return bool(re.search(r'(?:封|授|賜|赐|贈|赠|謚|谥)(?!號|号)[^封授賜赐贈赠謚谥]{0,25}$',prefix))

def mapping_rules(config):
 """Validate this descriptive implementation profile (not an executable DSL)."""
 if 'entity_rules' in config:
  result=config
 else:
  schema=config.get('schema',{})
  if schema.get('target_crm_version')!='7.1.3' or schema.get('implementation_profile')!='completed-endpoints-20261015':
   raise ValueError('Unsupported CRM mapping version/profile')
  entities=config['entity_type_mapping']['mappings'];relations=config['relation_mapping']['mappings']
  if len(entities)!=len(CLASSES) or len(relations)!=len(PREDS):raise ValueError('Duplicate or missing mapping entries')
  result={'entity_rules':{r['local_type']:{} for r in entities},'relation_rules':{r['local_predicate']:{'rule_id':'CRM713_'+r['local_predicate']} for r in relations}}
 if set(CLASSES)!=set(result['entity_rules']):raise ValueError('Entity rule coverage mismatch')
 if PREDS!=set(result['relation_rules']):raise ValueError('Relation rule coverage mismatch')
 return result

def build(entities,relations,config):
 config=mapping_rules(config)
 em={uid(e):e for e in entities}
 if any(not isinstance(id,str) or not id for id in em):raise ValueError('Missing entity ID')
 if len(em)!=len(entities):raise ValueError('Duplicate entity IDs')
 if len({r['relation_id'] for r in relations})!=len(relations):raise ValueError('Duplicate relation IDs')
 # Check before lookups in the temporal/title indexes as well.
 for r in relations:
  if r['predicate'] not in PREDS:raise ValueError('Unknown predicate '+r['predicate'])
  if r['subject_unified_id'] not in em or r['object_unified_id'] not in em:raise ValueError('Dangling endpoint '+r['relation_id'])
 g=Graph();g.bind('crm',CRM);g.bind('ex',EX);g.bind('um',UM);g.bind('src',SRC)
 types={}; auxiliary=[];trace=[];coverage=Counter();issues=[]
 def typ(node,c):g.add((node,RDF.type,CRM[c]));types.setdefault(node,set()).add(c)
 for id,e in em.items():
  et=e['entity_type']
  if et not in CLASSES:raise ValueError('Unknown type '+et)
  n=UM[id]; c=classify_artifact(e) if et=='Artifact' else CLASSES[et]
  g.add((n,RDF.type,EX[et]));typ(n,c or 'E1_CRM_Entity')
  for p in (RDFS.label,EX.hasPrimaryName):g.add((n,p,Literal(e.get('primary_name',''))))
  g.add((n,EX.entityType,Literal(et)))
  for v in e.get('volumes',[]):g.add((n,EX.inVolume,Literal(v)))
  for k,v in (e.get('unified_properties') or {}).items():
   if v is not None:g.add((n,EX[k],Literal(json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else str(v))))
 def aux(id,role,c,label,r):
  n=UM['aux/'+id+'/'+role];typ(n,c)
  g.add((n,RDFS.label,Literal(label)));g.add((n,EX.hasPrimaryName,Literal(label)))
  g.add((n,EX.derivedFromEntity,UM[id])) if id in em else g.add((n,EX.derivedFromRelation,EX[r['relation_id']]))
  g.add((n,EX.generatedByRule,Literal(config['relation_rules'][r['predicate']]['rule_id'])))
  g.add((n,EX.hasSource,SRC[r['source_id']]));g.add((n,EX.supportedByRelation,EX[r['relation_id']]))
  if r.get('evidence_text'):g.add((n,EX.evidence,Literal(r['evidence_text'])))
  auxiliary.append({'iri':str(n),'role':role,'class':c,'entity_or_relation_id':id,'relation_id':r['relation_id'],'source_id':r['source_id'],'rule_id':config['relation_rules'][r['predicate']]['rule_id']});return n
 def place(e,r):
  id=uid(e)
  if e['entity_type']=='Location':return UM[id]
  if e['entity_type']=='Temple':return aux(id,'site','E53_Place',e['primary_name'],r)
  return None
 def content(e,r):
  id=uid(e)
  if e['entity_type']!='Artifact':return None
  if 'E73_Information_Object' in types[UM[id]]:return UM[id]
  if artifact_kind(e) not in TEXTUAL_CARRIERS and not TEXT_CUE.search(r.get('evidence_text','')) and not TEXT_END.search(local_name(e)):return None
  n=aux(id,'content','E73_Information_Object',e['primary_name']+'（内容）',r)
  if 'E22_Human-Made_Object' in types[UM[id]]:g.add((UM[id],CRM.P128_carries,n))
  else:g.add((UM[id],EX.hasContent,n))
  return n
 def facet(e,r,role,cls):
  return aux(uid(e),role,cls,e['primary_name']+'（'+role+'）',r)
 def actor(e,r):
  if e['entity_type'] in ('Person','Organization'):return UM[uid(e)]
  if e['entity_type']=='Temple' and re.search(r'董事|住持|廟方|庙方|管理|委員|委员|會眾|会众',r.get('evidence_text','')):
   return facet(e,r,'organization','E74_Group')
  return None
 def spatial(e,r):
  if e['entity_type'] in ('Location','Temple'):return place(e,r)
  if e['entity_type']=='Artifact' and re.search(r'船|舟|殿|堂|廳|厅|樓|楼|宮|宫|廟|庙|館|馆|祠|箱|匣',e['primary_name']):
   return facet(e,r,'space','E53_Place')
  return None
 def physical(e,r):
  if e['entity_type']=='Artifact' and classify_artifact(e)=='E22_Human-Made_Object':return UM[uid(e)]
  if e['entity_type']=='Temple':return facet(e,r,'building','E22_Human-Made_Object')
  return None
 def residence_supported(e,loc,r):
  ev=r.get('evidence_text','');name=loc['primary_name']
  if not re.search(r'居|宅|住|寓|駐|驻|地址|會址|会址|館址|馆址|商戶|商户',ev):return False
  # A migration destination cannot automatically be attached to its origin.
  flat=re.sub(r'\s','',ev);target=re.sub(r'\s','',name)
  origin=re.search(r'(?:自|從|从)(.{1,25}?)(?:遷居|迁居|移居)',flat)
  if origin and target in origin.group(1):return False
  return True
 def interval(e,r,role='timespan'):
  n=aux(r['relation_id'],role,'E52_Time-Span',e['primary_name'],r);g.add((n,EX.timeExpression,UM[uid(e)]))
  year=year_number(e['primary_name'])
  if year is not None:g.add((n,CRM.P82_at_some_time_within,Literal(str(year),datatype=XSD.gYear)))
  return n
 def year_number(text):
  years=set(re.findall(r'(?<!\d)([12]\d{3})(?!\d)',text))
  return int(next(iter(years))) if len(years)==1 and not re.search(r'約|约|前|後|后|間|间|至|或|不詳|不详|[~～—–]',text) else None
 time_by_event={}
 for rr in relations:
  if rr.get('negation_flag'):continue
  if rr['predicate']=='Occurred_On' and em[rr['object_unified_id']]['entity_type']=='Time':
   y=year_number(em[rr['object_unified_id']]['primary_name'])
   if y is not None:time_by_event.setdefault((rr['source_id'],rr['subject_unified_id']),set()).add(y)
 def endpoint_year(e,r):
  if e['entity_type']=='Time':return year_number(e['primary_name'])
  ys=time_by_event.get((r['source_id'],uid(e)),set())
  return next(iter(ys)) if len(ys)==1 else None
 def work_activity(e,r):
  """Only type-supported creation/production or an explicit repair is expanded."""
  ev=r.get('evidence_text','')
  if re.search(r'擬|拟|請旨|请旨|懇請|恳请',ev) and not re.search(r'已|工竣|告竣',ev):return None,None,None
  n=UM[uid(e)]
  if e['entity_type']=='Artifact':
   if 'E73_Information_Object' in types[n]:
    act=aux(uid(e),'creation','E65_Creation',e['primary_name']+'（内容形成）',r);return act,'P94_has_created',n
   if 'E22_Human-Made_Object' in types[n]:
    if re.search(r'修葺|修繕|修缮|重修|修復|修复',ev):
     act=aux(uid(e),'modification','E11_Modification',e['primary_name']+'（修缮）',r);return act,'P31_has_modified',n
    if re.search(r'造|建|製|制|做|刻|立|書|书|撰|刊',ev):
     act=aux(uid(e),'production','E12_Production',e['primary_name']+'（制作）',r);return act,'P108_has_produced',n
  if e['entity_type']=='Temple' and re.search(r'建|修|造',ev):
   obj=physical(e,r)
   if re.search(r'修葺|修繕|修缮|重修|修復|修复',ev):
    act=aux(uid(e),'modification','E11_Modification',e['primary_name']+'（修缮）',r);return act,'P31_has_modified',obj
   act=aux(uid(e),'production','E12_Production',e['primary_name']+'（营建）',r);return act,'P108_has_produced',obj
  return None,None,None
 def content_exp(e,r):
  co=content(e,r)
  if co is not None:return co
  if e['entity_type']=='Artifact' and r['predicate']=='Authored_By':return facet(e,r,'content','E73_Information_Object')
  if e['entity_type']=='Temple' and re.search(r'聯|联|碑文|碑記|碑记|詩|诗',e['primary_name']):return facet(e,r,'content','E73_Information_Object')
  return None
 def incomplete_request(e,r):
  ev=re.sub(r'\s','',r.get('evidence_text',''));name=e['primary_name']
  return bool(re.search(r'^(?:擬|拟|請|请|懇|恳)',name) or re.search(r'(?:請|请|擬|拟)(?:加封|頒|颁)',ev) and not re.search(r'著頒|著颁|准予|已頒|已颁|准加封',ev))

 title_assertions={}
 for a in relations:
  if a['predicate']=='Awarded_To' and em[a['subject_unified_id']]['entity_type']=='HonorificTitle':
   title_assertions.setdefault((a['source_id'],a['object_unified_id']),[]).append(a)
 for r in relations:
  rid=r['relation_id'];p=r['predicate'];s=UM[r['subject_unified_id']];o=UM[r['object_unified_id']]
  if p not in PREDS:raise ValueError('Unknown predicate '+p)
  if r['subject_unified_id'] not in em or r['object_unified_id'] not in em:raise ValueError('Dangling endpoint '+rid)
  se=em[r['subject_unified_id']];oe=em[r['object_unified_id']];st=se['entity_type'];ot=oe['entity_type'];ev=r.get('evidence_text','');rn=EX[rid]
  is_neg=bool(r.get('negation_flag'))
  if not is_neg:g.add((s,EX[p],o))
  g.add((rn,RDF.type,EX.RelationAssertion));g.add((rn,EX.subject,s));g.add((rn,EX.object,o));g.add((rn,EX.predicate,EX[p]));g.add((rn,EX.hasSource,SRC[r['source_id']]));g.add((rn,EX.ruleId,Literal(config['relation_rules'][p]['rule_id'])))
  if is_neg:g.add((rn,EX.negationFlag,Literal(True)))
  if ev:g.add((rn,EX.evidence,Literal(ev)))
  for key in ('subject_mention_id','object_mention_id'):
   if r.get(key):g.add((rn,EX[key],Literal(r[key])))
  source=SRC[r['source_id']];g.add((source,RDF.type,EX.Source));g.add((source,EX.sourceId,Literal(r['source_id'])));g.add((source,EX.volume,Literal(r.get('volume',''))))
  mapped=[];mode='local_extension';reason=('Negated source assertion; excluded from affirmative CIDOC CRM statements' if is_neg else ('No generic CRM equivalence for this predicate' if p in ('Dedicated_To','Venerated_In','Split_From','Accompanied_By','Apotheosized_As') else 'Endpoint types or source evidence do not support the implemented CRM pattern'));rule=config['relation_rules'][p]['rule_id']
  def add(a,prop,b):g.add((a,CRM[prop],b));mapped.append([str(a),str(CRM[prop]),str(b)]);g.add((rn,EX.crmSubject,a));g.add((rn,EX.crmProperty,CRM[prop]));g.add((rn,EX.crmObject,b))
  flags=['negated_source_assertion'] if is_neg else [];scope='path'
  if is_neg:
   pass
  elif p in ('Occurred_At','Located_In'):
   dest=spatial(oe,r)
   if st=='Event':
    if p=='Occurred_At' and ot=='Artifact' and physical(oe,r) is not None:
     add(s,'P8_took_place_on_or_within',physical(oe,r));mode='direct'
    elif dest is not None:add(s,'P7_took_place_at',dest);mode='direct' if ot=='Location' else 'auxiliary'
   elif p=='Located_In' and dest is not None:
    if st in ('Location','Temple'):add(spatial(se,r),'P89_falls_within',dest);mode='direct' if st==ot=='Location' else 'auxiliary'
    elif st=='Artifact' and physical(se,r) is not None:add(s,'P53_has_former_or_current_location',dest);mode='direct' if ot=='Location' else 'auxiliary'
    elif st=='Organization' and residence_supported(se,oe,r):add(s,'P74_has_current_or_former_residence',dest);mode='direct' if ot=='Location' else 'auxiliary';scope='broader'
  elif p=='Occurred_On' and ot=='Time':
   if st=='Event':add(s,'P4_has_time-span',interval(oe,r));mode='auxiliary'
   elif st=='Artifact':
    act,pr,obj=work_activity(se,r)
    if act is not None:add(act,pr,obj);add(act,'P4_has_time-span',interval(oe,r));mode='eventification'
  elif p=='Participated_In' and ot=='Event':
   participant=actor(se,r)
   if participant is not None:add(o,'P11_had_participant',participant);mode='direct_reverse' if participant==s else 'auxiliary'
  elif p=='Affiliated_With':
   member=actor(se,r)
   if member is not None:
    if ot=='Organization' and not re.search(r'總督|总督|巡撫|巡抚|尚書|尚书|太監|太监|郎中|知縣|知县|官$',oe['primary_name']):
     add(o,'P107_has_current_or_former_member',member);mode='direct_reverse' if member==s else 'auxiliary';scope='broader'
    elif ot=='Temple':
     org=actor(oe,r)
     if org is not None:add(org,'P107_has_current_or_former_member',member);mode='auxiliary';scope='broader'
     elif residence_supported(se,oe,r):add(member,'P74_has_current_or_former_residence',spatial(oe,r));mode='auxiliary';scope='broader'
    elif ot=='Location' and residence_supported(se,oe,r):add(member,'P74_has_current_or_former_residence',o);mode='direct' if member==s else 'auxiliary';scope='broader'
  elif p=='Based_In' and ot in ('Location','Temple'):
   resident=actor(se,r)
   if resident is not None and residence_supported(se,oe,r):add(resident,'P74_has_current_or_former_residence',spatial(oe,r));mode='direct' if resident==s and ot=='Location' else 'auxiliary'
  elif p=='Recorded_In' and ot=='Artifact':
   co=content_exp(oe,r)
   if co is not None:
    kind=artifact_kind(oe)
    documentary=kind in TEXT_KINDS and kind not in ('诗','詩','詩集','诗集','传奇') or bool(re.search(r'史|志|誌|錄|录|檔|档|碑記|碑记|典|文獻|文献|報|报|册|冊',oe['primary_name']))
    if documentary:typ(co,'E31_Document');add(co,'P70_documents',s)
    else:add(co,'P67_refers_to',s);scope='broader'
    mode='direct_reverse' if co==o else 'auxiliary'
  elif p=='Authored_By':
   author=actor(oe,r);co=content_exp(se,r)
   if author is not None and co is not None:
    creation=aux(uid(se),'creation','E65_Creation',se['primary_name']+'（内容形成）',r)
    add(creation,'P94_has_created',co);add(creation,'P14_carried_out_by',author);mode='eventification'
    if co!=s and st!='Artifact' or co!=s and 'E22_Human-Made_Object' not in types[s]:scope='partial';flags.append('content_facet_requires_local_bridge')
  elif p=='Awarded_To' and ot in ('Person','Deity') and not incomplete_request(se,r):
   if st=='HonorificTitle':
    if conferral_supported(se['primary_name'],ev):
     # Reuse an attested, context-matching award event if one is available.
     candidates=[rr for rr in relations if rr['predicate']=='Awarded_To' and rr['source_id']==r['source_id'] and rr['object_unified_id']==r['object_unified_id'] and em[rr['subject_unified_id']]['entity_type']=='Event' and title_supported(se['primary_name'],rr.get('evidence_text','')) and not incomplete_request(em[rr['subject_unified_id']],rr)]
     evnodes={rr['subject_unified_id'] for rr in candidates}
     if len(evnodes)==1:assignment=UM[next(iter(evnodes))];typ(assignment,'E13_Attribute_Assignment');mode='combined'
     else:assignment=aux(rid,'assignment','E13_Attribute_Assignment',se['primary_name']+'（授封）',r);mode='eventification'
     add(assignment,'P140_assigned_attribute_to',o);add(assignment,'P141_assigned',s);typ(EX.AssignedHonorificTitle,'E55_Type');add(assignment,'P177_assigned_property_of_type',EX.AssignedHonorificTitle)
    elif title_supported(se['primary_name'],ev) and not re.search(r'俗稱|俗称|又名|誤|误',ev):add(o,'P2_has_type',s);mode='combined';scope='broader'
   elif st=='Event' and re.search(r'封|加|授|賜|赐|贈|赠|謚|谥|拔補|拔补',se['primary_name']):
    typ(s,'E13_Attribute_Assignment');add(s,'P140_assigned_attribute_to',o);typ(EX.AssignedHonorificTitle,'E55_Type');add(s,'P177_assigned_property_of_type',EX.AssignedHonorificTitle);mode='combined';scope='broader'
    matches=[rr for rr in title_assertions.get((r['source_id'],r['object_unified_id']),[]) if conferral_supported(em[rr['subject_unified_id']]['primary_name'],ev)]
    titles={rr['subject_unified_id'] for rr in matches}
    if len(titles)==1:add(s,'P141_assigned',UM[next(iter(titles))]);scope='path'
    else:flags.append('assigned_title_not_resolved')
  elif p in ('Commissioned_By','Sponsored_By'):
   responsible=actor(oe,r)
   if responsible is not None and not incomplete_request(se,r):
    if st=='Event':typ(s,'E7_Activity');add(s,'P14_carried_out_by',responsible);mode='direct';scope='broader'
    else:
     # Bare names/signatures alone do not establish funding or commissioning responsibility.
     supported=p=='Commissioned_By' and bool(re.search(r'敕|命|委|交|令|囑|嘱|撰|書|书|建|造|刻|立|製|制|修',ev)) or p=='Sponsored_By' and bool(re.search(r'捐|資|资|助|費|费|募|敬立|同立|仝立|倡建|重建|敬建',ev))
     if supported:
      act,pr,obj=work_activity(se,r)
      if act is not None:add(act,pr,obj);add(act,'P14_carried_out_by',responsible);mode='eventification';scope='broader'
  elif p=='Issued_By':
   issuer=actor(oe,r)
   if issuer is not None and not incomplete_request(se,r):
    if st=='Event' and re.search(r'頒|颁|發|发|敕|詔|诏|封|賜|赐|諭|谕|御書|御书',se['primary_name']):typ(s,'E7_Activity');add(s,'P14_carried_out_by',issuer);mode='direct';scope='broader'
    elif st=='HonorificTitle':
     recipients=[rr for rr in relations if rr['predicate']=='Awarded_To' and rr['source_id']==r['source_id'] and rr['subject_unified_id']==r['subject_unified_id']]
     targets={rr['object_unified_id'] for rr in recipients}
     if len(targets)==1:
      issuance=aux(rid,'title_issuance','E13_Attribute_Assignment',se['primary_name']+'（颁授）',r);add(issuance,'P140_assigned_attribute_to',UM[next(iter(targets))]);add(issuance,'P141_assigned',s);add(issuance,'P14_carried_out_by',issuer);typ(EX.AssignedHonorificTitle,'E55_Type');add(issuance,'P177_assigned_property_of_type',EX.AssignedHonorificTitle)
      for rr in recipients:g.add((issuance,EX.supportedByRelation,EX[rr['relation_id']]))
     else:
      # Issuance of a title is supported; an unrecorded recipient is not invented.
      issuance=aux(rid,'title_issuance','E7_Activity',se['primary_name']+'（颁布）',r);add(issuance,'P16_used_specific_object',s);add(issuance,'P14_carried_out_by',issuer);scope='broader';flags.append('title_issued_recipient_unknown')
     mode='eventification'
    elif st=='Artifact':
     doc=content_exp(se,r) or physical(se,r)
     if doc is not None:
      issuance=aux(rid,'document_issuance','E7_Activity',se['primary_name']+'（颁布）',r);add(issuance,'P16_used_specific_object',doc);add(issuance,'P14_carried_out_by',issuer);mode='eventification';scope='broader'
  elif p=='Precedes' and st in ('Event','Time') and ot in ('Event','Time'):
   a=endpoint_year(se,r);b=endpoint_year(oe,r);prop=None
   if a is not None and b is not None and a<b:prop='P183_ends_before_the_start_of'
   elif a is not None and b is not None and a>=b:flags.append('source_precedence_conflicts_or_same_year')
   flat=lambda x:re.sub(r'\s','',x)
   ae=flat(se['primary_name']);be=flat(oe['primary_name']);ee=flat(ev);ia=ee.find(ae);ib=ee.find(be)
   if prop is None and not (a is not None and b is not None) and ia>=0 and ib>ia+len(ae):
    between=ee[ia+len(ae):ib]
    if re.match(r'^(?:之?後|之?后|畢|毕|完竣|告竣)',between):prop='P182_ends_before_or_with_the_start_of'
    elif re.search(r'先開始|先开始|先起|始於|始于',between):prop='P176_starts_before_the_start_of'
   if prop:
    aa=interval(se,r,'preceding_span') if st=='Time' else s;bb=interval(oe,r,'following_span') if ot=='Time' else o;add(aa,prop,bb);mode='direct' if st==ot=='Event' else 'auxiliary'
  elif p=='Passed_Through':
   dest=spatial(oe,r)
   if dest is not None:
    if st=='Event':add(s,'P7_took_place_at',dest);mode='direct' if ot=='Location' else 'auxiliary';scope='partial'
    elif st in ('Person','Organization'):
     move=aux(rid,'movement','E9_Move',se['primary_name']+'（行经）',r)
     add(move,'P7_took_place_at',dest)
     if st=='Person':add(move,'P25_moved',s)
     else:add(move,'P11_had_participant',s)
     mode='eventification';scope='broader'
  elif p=='Enshrined_At' and st=='Artifact':
   dest=spatial(oe,r);obj=physical(se,r)
   if obj is not None and dest is not None:add(obj,'P53_has_former_or_current_location',dest);mode='direct' if ot=='Location' else 'auxiliary';scope='partial'
  elif p in ('Has_Divine_Function','Has_Function') and ot=='Concept':
   term=re.sub(r'\s','',oe['primary_name']);evidence=re.sub(r'\s','',ev)
   if p=='Has_Divine_Function' and term in ('海神','水神','海疆正神') and re.search(r'(?:係|系|是|爲|為)'+re.escape(term),evidence):typ(o,'E55_Type');add(s,'P2_has_type',o);mode='combined';scope='partial'
   elif p=='Has_Function' and st in ('Artifact','Temple') and re.search(r'用作|用於|用于|供作|專供|专供|用途|擬作|拟作|預定|预定|意在|設計|设计',ev):
    obj=physical(se,r)
    if obj is not None:
     purpose=facet(oe,r,'use_type','E55_Type');prop='P103_was_intended_for' if re.search(r'擬作|拟作|預定|预定|意在|設計|设计',ev) else 'P101_had_as_general_use';add(obj,prop,purpose);mode='auxiliary'
  elif p=='Depicts' and st=='Artifact':
   kind=artifact_kind(se)
   if kind in ('圖像','图像','圖畫','图画','繪畫','绘画','image','圖','图'):
    visual=facet(se,r,'visual','E36_Visual_Item');add(visual,'P138_represents',o);mode='auxiliary'
   elif physical(se,r) is not None and re.search(r'繪|绘|圖像|图像|畫像|画像|雕|塑像|神像|摹',ev):add(s,'P62_depicts',o);mode='direct'

  if mapped:reason='Source assertion and implemented semantic preconditions support CRM pattern'
  else:issues.append({'relation_id':rid,'predicate':p,'subject_type':st,'object_type':ot,'reason':reason,'rule_id':rule,'source_id':r['source_id']})
  coverage[mode]+=1;trace.append({'relation_id':rid,'predicate':p,'source_id':r['source_id'],'rule_id':rule,'mode':mode,'crm_triples':mapped,'local_assertion_retained':True,'reason':reason,'semantic_scope':scope if mapped else 'none','flags':flags})
 modeled=sum(bool([x for x in ts if x!='E1_CRM_Entity']) for n,ts in types.items() if str(n).startswith(str(UM)) and str(n).split('/')[-1] in em)
 stats={'entities':len(entities),'relations':len(relations),'triples':len(g),'entity_specific_crm_class_count':modeled,'entity_specific_crm_class_coverage':modeled/len(entities) if entities else 0,'source_relations_in_crm_patterns':len(relations)-coverage['local_extension'],'source_relation_crm_coverage':(len(relations)-coverage['local_extension'])/len(relations) if relations else 0,'mode_counts':dict(coverage),'auxiliary_nodes':len({a['iri'] for a in auxiliary}),'relation_trace_count':len(trace),'limitations':['Original CRM patterns retained where meaningful; targeted conditions and combinations applied. Coverage is not semantic correctness.','No era conversion or invented exact dates; explicit unique year only.','Unproved mappings retain original local assertion.','Source assertions are retained; mapping coverage does not measure historical correctness.']}
 stats['category_counts']={
  'crm_direct':coverage['direct']+coverage['direct_reverse'],
  'crm_conditional':coverage['auxiliary']+coverage['combined'],
  'eventification':coverage['eventification'],
  'local_extension':coverage['local_extension']}
 stats['semantic_scope_counts']=dict(Counter(t['semantic_scope'] for t in trace))
 stats['predicates_with_crm_expression']=len({t['predicate'] for t in trace if t['crm_triples']})
 return g,stats,trace,auxiliary,issues

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--root',required=True,type=Path);ap.add_argument('--entities',required=True,type=Path);ap.add_argument('--relations',required=True,type=Path);ap.add_argument('--config',required=True,type=Path);ap.add_argument('--output',required=True,type=Path);ap.add_argument('--reports',required=True,type=Path);a=ap.parse_args()
 root=a.root.resolve()
 for p in (a.output,a.reports):
  if root not in p.resolve().parents:raise ValueError('Outputs must stay in explicitly selected work root')
 config=json.loads(a.config.read_text(encoding='utf-8'));g,stats,trace,aux,issues=build(read(a.entities),read(a.relations),config)
 a.output.parent.mkdir(parents=True,exist_ok=True);a.reports.mkdir(parents=True,exist_ok=True)
 # Sorted N-Triples are also valid Turtle and make serialization repeatable.
 triples=sorted(' '.join(n.n3() for n in t)+' .' for t in g);a.output.write_bytes(('\n'.join(triples)+'\n').encode('utf-8'))
 stats['input_fingerprints']={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (a.entities,a.relations,a.config)}
 for name,d in [('conversion_summary.json',stats),('mapping_limitations.json',issues)]: (a.reports/name).write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 for name,ds in [('relation_crm_trace.jsonl',trace),('auxiliary_provenance.jsonl',aux)]: (a.reports/name).write_text(''.join(json.dumps(d,ensure_ascii=False)+'\n' for d in ds),encoding='utf-8')
 print(json.dumps(stats,ensure_ascii=False))
if __name__=='__main__':main()
