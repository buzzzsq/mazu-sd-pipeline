# CRM 映射与核验

- 转换脚本：`src/04_unified_graph/convert_to_ttl.py`（依据 `workspace/extraction/Schema/cidoc_crm_mapping.json` 导出 CIDOC CRM 7.1.3 RDF/Turtle，保留全部源断言与证据；带 `negation_flag=true` 的否定陈述仅以本地断言节点保留，不生成肯定式边）。
- 互操作复核：`src/06_application/cidoc_interop.py` 重建图谱与包内 `ontology/unified_crm_graph.ttl` 比对三元组集合，并使用 RDFLib 7.6.0 执行包内 4 条 SPARQL 查询。

## 互操作与本体约束复核命令

```bash
python src/06_application/cidoc_interop.py --root WORK --package PACKAGE --output WORK/crm
```

如提供官方 CIDOC CRM 7.1.3 RDF/XML 本体文件，可增加 `--ontology` 参数，或运行端到端核验脚本：

```bash
python tests/verify_crm_release.py \
  --package /absolute/path/to/v1.0.0 \
  --ontology /absolute/path/to/CIDOC_CRM_v7.1.3.rdf \
  --root /absolute/path/to/work \
  --output /absolute/path/to/work/crm-review
```

回归测试：

```bash
python -m unittest discover -s tests -v
```
