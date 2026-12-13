# Argus Legal Agent (`domains/legal`)

基于 **FastAPI + LangGraph** 构建的民商事法律智能体深模块，面向律所实务与企业合规场景提供“**三段论法律推理 + 神经符号硬门禁 + 确定性司法精算 + 原生 `.docx` 文书交付 + 多文档交叉质证 + 防篡改审计留痕**”全链路能力。

---

## 一、核心架构分层

| 层级 | 模块路径 | 核心职责 |
| :--- | :--- | :--- |
| **推理编排图** | `domains/legal/graph.py` | 多焦点（上限 3 焦点）红蓝辩法推演、事实核验、诉辩质询挂起（HITL）、心证报告生成 |
| **专业推理节点** | `domains/legal/agents/` | `focus_planner`（焦点规划）、`fact_extractor`（量化事实抽提）、`dialectic_arguer`（红蓝辩法推演）、`evidence_examiner`（证据质证）、`judge_adjudicator`（心证裁决）、`consultation_advisor`（咨询顾问）、`contract_drafter` / `contract_reviewer`（合同起草与审查）、`execution_advisor`（执行顾问）、`llm_client`（PII 双向脱敏 + 显式降级标记） |
| **神经符号硬门禁** | `domains/legal/gates/` | `LegalLogicGate`（综合准入/拦截）、`LimitationCalculator`（3年诉讼时效/20年最长权利/6个月转租异议期）、`UsuryEvaluator`（LPR 历史回溯查表 + 变相费用穿透）、`EstoppelDetector`（4类诉求冲突与禁反言）、`JurisdictionEvaluator`（仲裁排斥/或裁或诉无效/不动产专属管辖覆盖/劳动仲裁前置/级别管辖门槛）、`GuaranteeEvaluator`（民法典一般保证推定/6个月除斥期间/公司担保决议越权）、`procedural_advisory`（自动注入 LangGraph 心证与 SSE 遥测）、`legal_calculators`（诉讼费/保全费/分段LPR/迟延履行利息/劳动N/N+1/2N） |
| **法源与规则注册表** | `domains/legal/registry/` | `StatuteRegistry`（8大民商事案由构成要件与有效状态）、`TemporalGuard`（废止旧法拦截与溯及力提示）、`PrecedentRegistry`（指导案例精确案由隔离匹配）、`PlaybookRegistry`（企业审校规则防投毒准入）、`law_grounding`（`[CITE:xxx]` 引文账本核验与合规边界提示） |
| **文档/OCR/质证** | `domains/legal/documents/` | `document_parser`（PDF/DOCX/TXT/PNG 抽取与条款切片）、`ocr_engine`（离线 `rapidocr_onnxruntime` 扫描件识别）、`redline_exporter`（纯标准库 OOXML `<w:del>/<w:ins>` + `comments.xml` 修订导出，联动管辖仲裁与担保决议红线）、`pleading_exporter`（起诉状/答辩状/催告函/工作底稿/强制执行申请书/财产保全申请书六类 `.docx` 生成）、`dossier_exporter`（全案诉讼风险与证据工作册 `.docx` 统一导出）、`cross_doc_auditor`（跨文书金额/主体/日期矛盾排查、证据时间轴排序与多文件批量质证） |
| **安全与合规审计** | `domains/legal/security/` | `pii_guard`（身份证/统一信用代码/银行卡/手机/邮箱可逆占位脱敏）、`case_isolation`（`LEGAL_API_AUTH_TOKEN` 鉴权与租户/用户伦理墙 403 隔离）、`audit_trail`（SQLite SHA-256 哈希链防篡改日志，同时覆盖 REST 路由与双域流式协调器） |
| **评测与混合裁判** | `domains/legal/eval/` | 78 题 20 维度对抗基准测试（`adversarial_cases.yaml` + `legal_benchmark.py`）与 `HybridLegalJudge`（幻觉/废止法条硬上限压制及 SSE 实时自检评分） |

---

## 二、覆盖案由体系（8 大专题 + 综合兜底）

1. `民间借贷纠纷`（含 LPR 四倍上限、砍头息 `民法典第670条` 穿透、转租/担保关联审查）
2. `买卖合同纠纷`（违约金调减与品质异议检验期间）
3. `房屋租赁合同纠纷`（含转租 6 个月异议期 `民法典第718条`、装饰装修折价规则）
4. `建设工程施工合同纠纷`（挂靠/违法分包认定与工程价款优先受偿权）
5. `劳动争议纠纷`（N / N+1 / 2N / 未签合同二倍工资、3倍社平工资及12年封顶测算）
6. `机动车交通事故责任纠纷`（交强险/商业险赔付顺位与过错比例划分）
7. `公司股东出资与损害公司利益纠纷`（2024年7月1日生效新《公司法》第54条加速到期与第23条人格混同连带责任，关联最高院指导案例15号）
8. `知识产权与商业秘密侵权纠纷`（《反不正当竞争法》秘密点/保密性/价值性三要件与惩罚性赔偿，关联最高院指导案例217号）
9. `民商事综合纠纷`（未知或交叉未建档案由如“股权转让对赌回购”的保守兜底，严禁跨案由误配先例）

---

## 三、HTTP API 端点清单（`domains/legal/api/routes/legal_chat.py` & `legal_litigation.py`）

| 方法与路径 | 功能说明 | 安全与审计 |
| :--- | :--- | :--- |
| `GET /legal/workbench` | 自包含法律实务工作台 UI (`domains/legal/html/legal_workbench.html`) | 支持 Bearer Token & 租户/用户请求头配置 |
| `POST /legal/chat` | SSE 流式三段论辩法推演、门禁校验与可选 HITL 人工补证 | Token 401、伦理墙 403、PII 脱敏、审计链 |
| `POST /legal/parse-file` | 上传 PDF/DOCX/图片/文本解析主体、日期、三性诊断并自动触发扫描件 OCR | Token 401、扩展名白名单、`PARSE_FILE` 审计 |
| `POST /legal/parse-document` | 结构化文档解析与条款切分接口 | Token 401 |
| `GET /legal/statutes` | 检索有效法条与构成要件注册表 | Token 401 |
| `GET /legal/precedents` | 检索指导性案例注册表 | Token 401 |
| `POST /legal/export-redline` | 导出含 Word 原生修订追踪与右侧批注的 `.docx` 修订稿 | Token 401、`EXPORT_REDLINE` 审计 |
| `POST /legal/export-pleading` | 导出六类法院实务规范法律文书 `.docx`（起诉/答辩/催告/底稿/强制执行/财产保全） | Token 401、内置诉讼费/迟延利息与4倍LPR风险校验、`EXPORT_PLEADING` 审计 |
| `POST /legal/calculate` | 确定性司法测算（诉讼费/保全费、分段LPR利息、迟延履行利息、劳动赔偿） | Token 401 |
| `POST /legal/jurisdiction-check` | 民商事管辖权、或裁或诉无效仲裁、专属管辖覆盖与级别管辖判定 | Token 401、`JURISDICTION_CHECK` 审计 |
| `POST /legal/guarantee-check` | 民法典一般保证推定、6个月保证除斥期间及公司对外担保决议效力 | Token 401、`GUARANTEE_CHECK` 审计 |
| `GET / POST /legal/playbooks` | 查看及新增机构审校规则（经经验防投毒硬门禁过滤非法提示词与绝对化指令） | Token 401、`PLAYBOOK_UPSERT` 审计 |
| `POST /legal/cross-check` | 多文档交叉证据矛盾排查（金额/砍头息/主体/日期倒挂）、时间轴排序与要件覆盖 | Token 401、`CROSS_CHECK` 审计 |
| `POST /legal/cross-check-files` | 批量上传真实 PDF/DOCX/图片/文本执行跨文件质证与证据时间轴生成 | Token 401、`CROSS_CHECK_FILES` 审计 |
| `POST /legal/export-dossier` | 一站式导出汇总管辖、担保、诉讼费测算与跨文档时间轴的全案工作册 `.docx` | Token 401、`EXPORT_DOSSIER` 审计 |
| `GET /legal/audit-trail` | 按租户与用户检索合规审计记录并实时校验全表 SHA-256 哈希链完整性 | Token 401 |

---

## 四、快速验证与门禁命令

```powershell
# 1. 运行 78 题 20 维度法律对抗基准（要求 100% 通过）
python scripts/run_ci_eval.py --mode legal --threshold 1.0

# 2. 运行法律深模块及 API 契约单元测试（跳过高成本 LLM 评测套件）
pytest tests/unit/legal tests/unit/api/test_legal_stream_coordinator.py tests/unit/api/test_legal_chat_endpoint.py -o "addopts=" -q

# 3. 运行静态代码质量审计（零 ERROR / 零 WARN）
python scripts/code_quality_audit.py
```
