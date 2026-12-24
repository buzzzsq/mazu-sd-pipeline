# 妈祖活态文化遗产结构化数据集配套代码

配套仓库提供数据集构建、发布导出与论文结果复现脚本。数据集见 [Mazu Living Heritage Dataset](https://doi.org/10.5281/zenodo.24928141)。

## 环境

实测环境：Windows、Python 3.9.11、RDFLib 7.6.0。

```bash
python -m pip install -r requirements.txt
```

## 从发布包复现核验

在仓库根目录运行。将 `PACKAGE` 替换为解压后含 `manifest.json` 的发布包目录，将 `WORK` 替换为独立工作目录（以下命令可离线运行，无需 API 密钥）：

```bash
python src/07_release_export/rebuild_manifest.py --root WORK --release PACKAGE --verify
python src/07_release_export/validate_schema.py --root WORK --release PACKAGE
python src/05_evaluation/check_relation_schema.py --root WORK --release PACKAGE
python src/04_unified_graph/build_unified_graph.py --root WORK --verify-release PACKAGE
python src/05_evaluation/metrics_all.py --root WORK --release PACKAGE --output WORK/quality.json
python src/05_evaluation/metrics_protocol_v1.py --release PACKAGE --output WORK/extraction/result.json --verify-order-invariance
python src/06_application/cidoc_interop.py --root WORK --package PACKAGE --output WORK/crm
python src/06_application/cidoc_charts.py --root WORK --coverage WORK/crm/coverage_report.json --output WORK/figures
```

如有同版完整转录文本，可额外复算关系证据定位率：

```bash
python src/05_evaluation/check_evidence_localization.py --root WORK --release PACKAGE --sources DA_DIR --sources BE_DIR --sources DL_DIR
```

运行单元测试：

```bash
python -m unittest discover -s tests -v
```

## 从语料运行管线

所有脚本均通过 `--root` 或环境变量 `MAZU_SD_ROOT` 指定工作根目录，默认路径映射见 `src/common/paths.py`（可用 `paths.json` 覆盖）。调用模型阶段需设置 `DEEPSEEK_API_KEY` 或在工作根提供密钥文件。

1. 抽取与修正：`01_extraction/mazu_pipeline.py`
2. 卷内消歧：`02_volume_disambiguation/align_entities.py` → `generate_candidates.py` → `disambiguation_pipeline.py`
3. 跨卷消歧：`03_cross_volume/align_cross_volume.py` → `cross_volume_disambiguation.py`
4. 统一图谱与 RDF：`04_unified_graph/build_unified_graph.py` → `convert_to_ttl.py` → `validate_crm.py`
5. 发布导出与校验：`07_release_export/export_release_renamed.py` → `export_csv.py` → `validate_schema.py` → `rebuild_manifest.py`

更多命令参数见 [复现说明](docs/复现说明.md)、[发布包生成](docs/发布包生成.md)、[CRM 映射与核验](docs/CRM映射与核验.md)。

## 仓库文件说明

### 根目录
| 文件 | 用途 |
|---|---|
| `requirements.txt` | Python 依赖清单 |
| `LICENSE` | 代码开源许可（MIT） |
| `README.md` | 仓库入口、复现命令与文件说明 |

### `src/` 源码
| 文件 | 用途 |
|---|---|
| `01_extraction/mazu_pipeline.py` | 三阶段知识抽取、审校、裁断、校验与聚合主入口 |
| `01_extraction/mazu_rules.py` | 10 类实体、23 种关系谓词定义与自动校验/规范化规则 |
| `02_volume_disambiguation/align_entities.py` | 按卷对齐抽取结果，生成卷内初始规范实体与链接 |
| `02_volume_disambiguation/generate_candidates.py` | 生成卷内同名与异名消歧候选对 |
| `02_volume_disambiguation/disambiguation_pipeline.py` | 执行卷内规则与大模型消歧、合并拆分及链接重定向 |
| `02_volume_disambiguation/split_parent_guard.py` | 检查停用规范实体与拆分父节点链接一致性 |
| `03_cross_volume/align_cross_volume.py` | 对齐三卷规范实体，生成跨卷初始组与候选对 |
| `03_cross_volume/cross_volume_disambiguation.py` | 执行跨卷实体消歧并输出跨卷等价组 |
| `04_unified_graph/build_unified_graph.py` | 汇总生成统一实体、统一关系、统一链接三表，或核验发布包统一层 |
| `04_unified_graph/collect_stats.py` | 统计统一图谱实体类型、卷覆盖与关系分布 |
| `04_unified_graph/generate_data_dictionary.py` | 扫描数据表自动生成字段字典草稿 |
| `04_unified_graph/convert_to_ttl.py` | 将统一实体与关系转换为 CIDOC CRM 7.1.3 RDF/Turtle 图谱并输出映射报告 |
| `04_unified_graph/time_resolver.py` | 解析历史时间表达并提取明确公历年份供 CRM 时间区间导出 |
| `04_unified_graph/validate_crm.py` | 校验导出 RDF 图谱的 CRM 本体约束、域值范围与溯源完整性 |
| `05_evaluation/metrics_all.py` | 从发布包复算抽取精确指标与人工消歧一致率 |
| `05_evaluation/metrics_protocol_v1.py` | 按篇内精确名称集合协议计算逐键/逐篇指标并校验顺序不变性 |
| `05_evaluation/check_relation_schema.py` | 校验统一链接与 23 种关系谓词的主客体类型约束 |
| `05_evaluation/check_evidence_localization.py` | 对照完整转录文本复算关系原文证据定位率 |
| `06_application/cidoc_interop.py` | 重建并比对发布包 RDF 图谱，使用 RDFLib 执行包内 4 条 SPARQL 查询 |
| `06_application/cidoc_charts.py` | 读取 CRM 映射覆盖报告并绘制统计图 |
| `07_release_export/export_release_renamed.py` | 将统一层 `unified_id` 规范重命名为发布边界字段 `entities_unified_id` |
| `07_release_export/export_csv.py` | 将核心 JSONL 数据表导出为 UTF-8 无 BOM 的 CSV 文件并回读校验 |
| `07_release_export/validate_schema.py` | 依据 JSON Schema 校验发布包 6 张核心记录表 |
| `07_release_export/rebuild_manifest.py` | 生成或按字节数与 SHA-256 校验发布包 `manifest.json` |
| `common/cli.py` | 统一解析命令行 `--root` 与工作路径参数 |
| `common/paths.py` | 集中登记各阶段输入输出逻辑路径并支持 `paths.json` 覆盖 |
| `common/match_core.py` | 提供文本基础归一化、实体/关系名称键构建与精确匹配函数 |

### `tests/` 测试与核验
| 文件 | 用途 |
|---|---|
| `tests/test_completed_crm_mapping.py` | 19 项 CIDOC CRM 映射分支与否定极性规则测试 |
| `tests/test_crm_profile.py` | CRM 映射配置、查询与本体约束单元测试 |
| `tests/test_metrics_protocol_v1.py` | 名称集合评分协议与顺序不变性单元测试 |
| `tests/test_resolution_targets.py` | 消歧合并链、拆分与停用目标解析单元测试 |
| `tests/verify_crm_release.py` | 对独立发布包执行全图三元组比对、本体约束与 SPARQL 端到端复核 |

### `workspace/` 配置与模板
| 文件 | 用途 |
|---|---|
| `workspace/paths.json.example` | 自定义工作路径覆盖模板 |
| `workspace/extraction/Schema/mazu_scidata_schema.json` | 发布数据 JSON Schema 校验规则 |
| `workspace/extraction/Schema/cidoc_crm_mapping.json` | CIDOC CRM 7.1.3 实体与关系映射契约配置 |
| `workspace/extraction/Schema/era_start_year.json` | 历史年号起始年份对照表 |
| `workspace/extraction/config/extraction_config.template.json` | 抽取阶段模型与并发参数模板 |
| `workspace/extraction/llm/key.txt.example` | 模型 API 密钥占位模板 |
| `workspace/extraction/prompts/stage1_extraction_prompt.txt` | 第一阶段初抽提示词 |
| `workspace/extraction/prompts/stage2_review_prompt.txt` | 第二阶段审校提示词 |
| `workspace/extraction/prompts/stage3_adjudication_prompt.txt` | 第三阶段裁断提示词 |
| `workspace/volume_disambiguation/config/alignment_rules.json` | 卷内对齐与规范化规则 |
| `workspace/volume_disambiguation/config/disambiguation_rules.json` | 卷内规则消歧与候选召回配置 |
| `workspace/volume_disambiguation/DL/config/llm_review_config.json` | 卷内大模型消歧调用配置 |
| `workspace/cross_volume/config/cross_volume_config.json` | 跨卷对齐与分组配置 |
| `workspace/cross_volume/config/cross_volume_disambiguation_rules.json` | 跨卷消歧规则配置 |
| `workspace/cross_volume/config/llm_review_config.json` | 跨卷大模型消歧调用配置 |

### `docs/` 补充文档
| 文件 | 用途 |
|---|---|
| `docs/复现说明.md` | 论文各项指标对应的发布包输入与语料运行步骤 |
| `docs/发布包生成.md` | 发布包导出、CSV 生成与校验命令 |
| `docs/CRM映射与核验.md` | CIDOC CRM 图谱重建、本体约束与 SPARQL 复核命令 |
