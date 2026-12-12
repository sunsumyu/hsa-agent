# 针对性面试题库与高分作答指南（匹配 4 类目标 JD）

> 本文档结合个人简历（Java 高并发 + Python/LangGraph AI Agent 双栈）与 `argus-agent` 真实工程资产，针对 **AI 落地负责人（20–40K）**、**Agent 开发工程师（15–20K）**、**Agent/RAG/评测（10–15K）** 与 **AI 工作流/Skill 封装（8–13K）** 四类目标岗位，提炼 **12 道高频核心面试题** 与可直接复用的作答框架。
>
> 🔗 配套基础题库：[ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md](ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md) ｜ [RECENT_INTERVIEW_QA_DEEP_DIVE.md](RECENT_INTERVIEW_QA_DEEP_DIVE.md) ｜ [docs/README.md](README.md)

---

## 目录

### 模块 A：AI 落地负责人（JD 4 · 20–40K 核心必考）
- [Q1. Codex / Cursor / Claude Code 是怎么“读仓库、改多文件、跑测试”的？](#q1-codex--cursor--claude-code-是怎么读仓库改多文件跑测试的)
- [Q2. 为什么写 `AGENTS.md`？怎么划定“AI 能自己干什么、什么必须人审”的边界？](#q2-为什么写-agentsmd怎么划定ai-能自己干什么什么必须人审的边界)
- [Q3. 怎么把 AI 编程 Agent 挂进 Git / CI/CD 流水线，防止在团队里越改越乱？](#q3-怎么把-ai-编程-agent-挂进-git--cicd-流水线防止在团队里越改越乱)
- [Q4. 怎么把方法复制到产品、运营、客服、财务等非研发部门，并算清 ROI？](#q4-怎么把方法复制到产品运营客服财务等非研发部门并算清-roi)
- [Q5. 请讲一个真实案例：原来怎么做、接 AI 后怎么做、省了多少时间？](#q5-请讲一个真实案例原来怎么做接-ai-后怎么做省了多少时间)

### 模块 B：Agent 编排、稳定性与安全出口（JD 1 · 15–20K / JD 2 必考）
- [Q6. LangGraph 多智能体怎么保证“稳定可控”，不进入死循环？Checkpointer 怎么用？](#q6-langgraph-多智能体怎么保证稳定可控不进入死循环checkpointer-怎么用)
- [Q7. 模型 JSON 截断、工具调用失败或生成错误 SQL 怎么办？](#q7-模型-json-截断工具调用失败或生成错误-sql-怎么办)
- [Q8. FastAPI + SSE 流式输出时，如何防止内部思维链、表名或 SQL 泄露给普通用户？](#q8-fastapi--sse-流式输出时如何防止内部思维链表名或-sql-泄露给普通用户)

### 模块 C：RAG 调优、上下文工程与离线评测（JD 2 · 10–15K / JD 1/4 重点）
- [Q9. 企业知识库 RAG 怎么解决“召回不准”和“上下文溢出”？](#q9-企业知识库-rag-怎么解决召回不准和上下文溢出)
- [Q10. 如何证明你的 Agent 不是“Demo 级”？可观测与离线评测体系怎么建？](#q10-如何证明你的-agent-不是demo-级可观测与离线评测体系怎么建)

### 模块 D：Skill/MCP 封装与 Java/Python 跨栈集成（JD 3 / JD 1/4 加分项）
- [Q11. Skill、MCP 和普通 Function Calling 有什么区别？如何做权限与复用设计？](#q11-skillmcp-和普通-function-calling-有什么区别如何做权限与复用设计)
- [Q12. Python AI Agent 如何无缝集成到企业现有的 Java 微服务架构中？](#q12-python-ai-agent-如何无缝集成到企业现有的-java-微服务架构中)

---

## 模块 A：AI 落地负责人（JD 4 · 20–40K 核心必考）

### Q1. Codex / Cursor / Claude Code 是怎么“读仓库、改多文件、跑测试”的？

**考察意图**：判断你是否真正理解 Coding Agent 的底层工作机制，而不是只把它当黑盒聊天框用。

**高分作答要点**：
1. **读仓库（按需检索，而非全量塞入）**：
   - 先读仓库级规范文件（如 `AGENTS.md`、`CONTEXT.md`）建立全局边界与术语共识；
   - 再用 `rg` / AST 符号定位或目录树扫描精准找到相关函数、类与调用点，按行号区间局部读取（避免几万行代码撑爆上下文窗口、引发注意力稀释）。
2. **改多文件（结构化局部 Patch）**：
   - 基于精确上下文锚点（Target/Replacement 或 Unified Diff）做跨文件局部编辑，而不是整文件重写（整文件重写极易丢注释、改坏无关逻辑）；
   - 通过清晰的接口接缝与规约文档（如先写 Spec/接口契约再分模块改码）保证多文件修改的一致性。
3. **跑测试（沙箱反馈闭环）**：
   - 在受控终端里运行定向单测或静态检查（如 `pytest tests/unit -o "addopts="`、`code_quality_audit.py`），捕获真实退出码与报错堆栈，把错误反馈作为下一轮修复的客观依据，直到全绿才结束任务。

---

### Q2. 为什么写 `AGENTS.md`？怎么划定“AI 能自己干什么、什么必须人审”的边界？

**考察意图**：考察工程治理能力——能否用制度和门禁管住 AI 的不确定性，体现“不夸大也不低估 AI”。

**高分作答要点（直接结合本仓库实践）**：
1. **为什么需要 `AGENTS.md`**：Prompt 写得再长也只管单次对话；只有把**架构分层、禁止事项、目录边界、验证命令**固化在仓库根目录的 `AGENTS.md`（并配合 `CONTEXT.md` 领域词典），每个开发者、每条 Agent 会话才能共享同一套工程宪法。
2. **AI 自治 vs 人工/门禁审批的清晰边界**：
   - **AI 可自主完成**：按既定 Spec 拆解任务、跨文件编码、补写离线单元测试、运行只读诊断工具（`tools/dev_toolkit.py`）、执行静态质量审计与零 LLM 成本单测。
   - **必须由确定性门禁 + 人工审批把关**：
     1. **高风险核心区修改**（如本项目中的 SQL AST 安全门禁、出站策略表 `app/api/egress/policy.py`、基准真值数据集 `scratch/*.json`）必须人工 Review；
     2. **高成本/外部副作用操作**（消耗真实 Token 的全量 LLM 评测 `pytest`、生产库写入、合入主干 PR）严禁 AI 默认裸跑，必须显式触发与人审合入；
     3. **所有合并动作以退出码为准**：单测 + `code_quality_audit.py` + 门禁评测全过才允许进入人工 CR。

---

### Q3. 怎么把 AI 编程 Agent 挂进 Git / CI/CD 流水线，防止在团队里越改越乱？

**考察意图**：考察能否从“个人用 Cursor 写代码”升级到“团队级 Git/CI 自动化流水线”。

**高分作答要点（100% 对齐本仓库真实落地架构）**：
1. **五步工程闭环（开发侧智能辅助 + 云端 CI 纯确定性守门）**：
   - **① 规范先行拆解（SDD）**：新需求严禁直接让 Agent 改码，先输出设计规格书（`docs/superpowers/specs/`）与实施计划（`docs/superpowers/plans/`），人审确认架构接缝后再按子任务拆解执行；
   - **② 特性分支隔离 + TDD 红绿循环**：在独立 `feat/*` 或 `fix/*` 分支上遵循 Red-Green-Refactor（先写 `*_red.py` 失败契约单测，再改实现至绿灯）；
   - **③ 开发侧双轴 Sub-Agent 初审**：提 PR 前，派发独立评审子智能体按 **Spec 合规度（Spec Compliance）** 与 **工程规范（Code Quality，对照 `AGENTS.md`）** 双维度做 Diff 审查并留存审查报告（如 `.superpowers/sdd/.../task-*-review.md`），通过后提交 PR；
   - **④ 云端 GitHub Actions 确定性硬门禁**：PR 触发 [`.github/workflows/quality_gate.yml`](../.github/workflows/quality_gate.yml)，自动执行 AST 静态代码质量审计（`scripts/code_quality_audit.py`）、出口门禁守卫（`tests/unit/egress`）、深模块契约单测及双域离线基准门禁（`run_ci_eval.py --mode local --threshold 0.90` 与 `--mode legal --threshold 1.0`）。**刻意不在云端 CI 烧大模型 Token**，既防账单失控，又保证 CI 结果 100% 确定可复现（若团队需要 PR 自动刷评论，挂接 Webhook 复用同一套 `AGENTS.md` 审查提示词即可）；
   - **⑤ 人工终审合入**：研发负责人聚焦核心业务逻辑与高风险门禁变更（如 `egress/policy.py`、SQL AST 规则）做最终拍板合入。
2. **防止“越改越乱”的 3 个工程抓手**：
   - **统一只读工具箱收口**：禁止 AI 随手在目录里新建一次性探测脚本，统一走封装好的 CLI（[tools/dev_toolkit.py](../tools/dev_toolkit.py)）；
   - **文档与索引同步门禁**：及时整理归档过期方案（[docs/README.md](README.md) 与 [docs/archive/](archive/README.md)），防止 AI 读到过时文档产生错误设计；
   - **离线回归基线**：每次策略或 Prompt 改动必须跑离线回归集，绝不允许凭“感觉变好了”合入代码。

---

### Q4. 怎么把方法复制到产品、运营、客服、财务等非研发部门，并算清 ROI？

**考察意图**：JD 4 最核心的区分度——你不是只服务研发，而是要带动全公司。

**高分作答要点**：
1. **四步复制法（不靠纯讲 PPT）**：
   - **第一步：选高频痛点切入**（不搞全员一刀切）：先找产品（需求拆解/原型/PRD 规范检查）、运营（周报/活动文案/数据清洗）、客服（知识库问答/工单归类）、财务（发票/合同字段核对/对账异常初筛）中最耗时、规则相对明确的 1–2 个场景。
   - **第二步：模板化与工具封装**：非研发不懂写 Prompt 也不懂代码，必须把底层能力封装成**开箱即用的工作流模板 / 表单式工具 / 轻量 MCP 工具 + 一页纸操作手册**（类似我在业务侧把复杂医保 SQL 核查封装成自然语言提问 + 确定性报告输出）。
   - **第三步：培养部门“种子用户”**：每个部门先带出 1–2 个跑出真实省时效果的骨干，用内部真实案例现身说法，比技术部自上而下强推有效得多。
   - **第四步：建立可量化 ROI 账本**：
     - **研发线指标**：需求从拆解到提 PR 的交付周期、单元测试覆盖率、线上 Bug 率/返工率、AI 辅助代码采纳率与审查节省工时；
     - **业务线指标**：单次文档/工单/核查处理时长（如初审耗时对比）、人工复核打回率、Token 成本与节省人天换算。

---

### Q5. 请讲一个真实案例：原来怎么做、接 AI 后怎么做、省了多少时间？

**作答模板（基于本仓库真实治理经历，面试可直接套用）**：
- **背景与痛点（原来怎么做）**：
  在医保智能审计项目高频迭代阶段，每次排查 ClickHouse 宽表数据、模型连通性或运行日志时，研发和 AI 都会在 `scratch/` 临时目录随手写一次性探测脚本，历史曾累积了 **500+ 个零散脚本**；同时早期 Prompt 与架构规范分散，AI 改码时经常出现业务口径偏移（如主客体条件写反）、跨模块接口改漏，单次排障与跨模块联调返工往往耗费数小时。
- **接入规范与工具链后怎么做**：
  1. **立宪法与词典**：编写仓库级 [AGENTS.md](../AGENTS.md) 与 [CONTEXT.md](../CONTEXT.md)，明确禁止乱建探测脚本、明确 AI 自治与门禁边界；
  2. **封装统一工具与 Skill**：将查表、模型探活、Neo4j 诊断、日志分析收敛进统一只读 CLI [tools/dev_toolkit.py](../tools/dev_toolkit.py)（内置结果截断保护上下文窗口），并注册为项目级 Agent Skill（`argus-dev-tools` / `argus-runbook`）；
  3. **挂接自动化回归**：配合 SDD/TDD 规约与离线门禁脚本（`code_quality_audit.py`、`run_ci_eval.py`、`pytest tests/unit -o "addopts="`）做快速验证。
- **量化结果**：
  - 彻底消除了临时探测脚本倾倒，排查动作从“每次重写脚本 + 人工对字段”缩短为**单条 CLI 秒级只读查询**；
  - 结合状态机与 AST 门禁落地，复杂多轮审计任务成功率从 **75% 提升至 89%**，SQL 首次执行成功率达 **92%**，业务单案初审效率提升 **40%**。

---

## 模块 B：Agent 编排、稳定性与安全出口（JD 1 · 15–20K / JD 2 必考）

### Q6. LangGraph 多智能体怎么保证“稳定可控”，不进入死循环？Checkpointer 怎么用？

**高分作答要点**：
1. **为什么不用纯 ReAct 自由循环**：纯 ReAct 在复杂企业任务中容易陷入无限调工具、上下文爆炸和目标漂移。我们采用 **“SOP 确定性主干 + 局部有界反思环”**：`Planner → Coder → Critic → Consolidator`。
2. **防死循环三重保险**：
   - **认知解耦**：`Planner` 只锁定 `AuditSubject` / `ViolationFeature` / `Archetype`，不写 SQL；`Coder` 只负责语法合成；
   - **有界重试（Bounded Retry）**：`Critic` 诊断空集或语法错误后携带诊断记忆驱动 `Coder` 纠错，但严格设定重试上限与诊断降级策略（`ReflectionDiagnosticPolicy`），超限即输出受限核查报告，绝不死循环；
   - **状态隔离**：子图执行通过隔离状态边界（`execution_subgraph`）防止中间脏消息污染主会话状态。
3. **Checkpointer 三态持久化与断点续跑**（[app/core/checkpointer.py](../app/core/checkpointer.py)）：通过配置工厂支持 `POSTGRES`（生产多实例集群 `AsyncPostgresSaver` + `AsyncConnectionPool`）、`SQLITE`（单机私有化 `AsyncSqliteSaver`）与 `MEMORY`（离线单测 `MemorySaver`）无缝切换，内置 `assert_state_serializable()` 防不可序列化对象入态，长链路中断后可按会话断点恢复。

---

### Q7. 模型 JSON 截断、工具调用失败或生成错误 SQL 怎么办？

> **高频连环追问**：`json-repair` 修完括号后内容不还是残缺的吗？修不了怎么办？语法/AST 状态机受控解码能防截断吗，是不是只针对开源模型？

**考察意图**：高手面试官一定会追问——“`json-repair` 只能把没闭合的引号和大括号补上，被腰斩的 SQL 或缺失字段不还是错的吗？”只答 `json-repair` 会被认为没踩过真实生产坑。

**高分作答要点（对齐本仓库 [structured_output_guard.py](../app/core/protocol/structured_output_guard.py) 与 [tool_normalizer.py](../app/core/protocol/tool_normalizer.py) 四层防御实现）**：

1. **第一层：源头防截断（把长文本剥离出 JSON，避免撞 `max_tokens`）**
   - 截断根因往往是让模型在同一个 JSON 里既塞大段思维草稿/长篇报告又塞工具参数。我们一方面将五章节长报告改为 Python 确定性渲染（只让模型输出百字结论），另一方面在 `StructuredOutputGuard` 中先剥离 `<think>/<thought>` 块并拦截英文草稿外溢（`has_english_draft_leakage`），支持原生受控解码的模型优先走 `with_structured_output`（`source="native"`）。

2. **第二层：本地语法自愈 + 语义完整性二次硬校验（绝不盲信 `json-repair`！）**
   - **区分“格式瑕疵”与“内容腰斩”**：`json.loads` 失败时才降级调 `json_repair`（仅用于救回尾随逗号、单引号、漏写末尾 `}` 等完整输出下的轻微语法瑕疵，标记 `source="repaired_local"`）。
   - **怎么防“括号补上了，但里面内容被截断了一半”？靠两道后置硬门槛**：
     1. **结构化对象过 Pydantic `model_validate`**：若因截断导致必填字段缺失、枚举砍半或类型不符，Pydantic 立即抛 `ValidationError` 拦下，绝不把残缺字典放行；
     2. **工具调用过网关残缺丢弃 + `sqlglot` AST 校验**：在 [tool_normalizer.py](../app/core/protocol/tool_normalizer.py) 中，若检测到流式工具参数未闭合（`raw_arguments` 残缺）直接在网关层丢弃该调用；即便字符串被补齐引号放进 `sql` 字段（如 `"SELECT ... WHERE setl_ti"`），紧接着过 `sqlglot` AST 解析也会因语法树不完整当场拦截，绝不会发往 ClickHouse。

3. **第三层：真截断或本地修不了怎么办？—— 带精确错误定位的有界 LLM 重试（`source="repaired_llm"`）**
   - 本地解析或 Pydantic / AST 校验失败后，**不盲目原样重跑**，而是由 `StructuredOutputGuard.build_repair_prompt()` 提取精确的错误字段路径与原因（`loc: msg`）+ 目标字段清单 + 原输出片段，拼成紧凑纠错提示词驱动模型做 **1~2 次有界修复重试（`max_repair_retries`）**（SQL 链路则由 `Critic` 携带 AST 报错原因驱动 `Coder` 精简重写）。

4. **第四层：重试耗尽依然失败怎么办？—— 确定性规则降级（`source="fallback"`，绝不裸抛 500）**
   - 达到重试上限仍未通过校验时，触发注入的确定性兜底函数 `fallback_fn`：例如动态调度器（[dynamic_supervisor.py](../domains/hsa/multi_agent/dynamic_supervisor.py)）自动回退到规则默认执行计划；SQL 反思环（`ReflectionDiagnosticPolicy`）触发逃生舱熔断，输出带诊断说明的受限核查报告；最终涉案金额统一由 Python 剥离 `UNION ALL` 尾行确定性核算。

5. **高频追问深挖：语法/AST 状态机（受控解码 Constrained Decoding）能防截断吗？是不是只针对开源模型？**
   - **能 100% 防“格式写歪”，但防不了 `max_tokens` 物理硬截断**：`XGrammar` / `Outlines` / `llguidance` 等有限状态机（FSM）或下推自动机（PDA）在每步采样前将非法 Token 的 Logits 屏蔽为 $-\infty$，可杜绝 JSON 外吐废话与括号语法错误；但一旦生成撞上长度上限（响应返回 **`finish_reason == "length"`**），推理引擎强制停机时自动机括号栈尚未弹空到终结态，输出照样停在半截。工程上判定真截断的第一信号就是检查 `finish_reason == "length"`。
   - **开源自建 vs 闭源商业 API 的控制粒度边界**：

     | 对比维度 | 开源自部署（vLLM / SGLang / llama.cpp） | 闭源商业 API（OpenAI / Claude / Gemini / DeepSeek / 豆包 / Qwen） |
     | :--- | :--- | :--- |
     | **底层状态机** | 完全开放挂载 `XGrammar` / `Outlines` 直接操作 Logits | 服务端已内置（如 `response_format: json_schema` + `strict: true` 底层运行 `llguidance`） |
     | **约束粒度** | 支持**任意自定义 EBNF/CFG 文法**（甚至可在解码层直接锁死 ClickHouse SQL 子集语法） | 通常**只开放 JSON Schema**（能锁住外层 `{"sql": "..."}` 结构，**锁不住字符串内部 SQL 的语法树与业务逻辑矛盾**） |
     | **工程局限** | 复杂 Grammar 首次编译有开销；需自运维 GPU | 多模型路由下各家对复杂嵌套 Schema 支持不一（易报 `400`）；部分模型开启 Thinking 后与强制 Schema 冲突 |

   - **闭环总结**：这正是 `StructuredOutputGuard` 设计 `prefer_native_schema`（优先借力原生受控解码）的同时，仍必须保留 **`Pydantic` + `sqlglot` AST 后置校验 + 有界诊断重试 + 确定性降级** 的根本原因。

---

### Q8. FastAPI + SSE 流式输出时，如何防止内部思维链、表名或 SQL 泄露给普通用户？

**高分作答要点（直接对应仓库最新落地的 `EgressGate` 架构）**：
1. **反模式**：在每个 `yield` 点各自写正则替换，或者对流式切分后的碎片逐片脱敏（标识符一旦被切开就漏网），或者前端折叠隐藏（接口抓包依然裸奔）。
2. **正确方案——出口单一通道（`app/api/egress`）**：
   - **按来源定级**：所有出站内容封装为 `OutboundItem`，由 `policy.py` 唯一策略表按“事件类型 + 节点角色”定级（`ANSWER` / `PROGRESS` 对普通用户可见；`REASONING` 思维链、`TOOL_IO` 工具 SQL、`TELEMETRY` 遥测、`DIAGNOSTIC` 仅管理员可见）。
   - **服务端受众确认**：管理员身份仅由服务端 `ARGUS_ADMIN_TOKEN` 或本机直连确认，绝不信任客户端请求头自报角色。
   - **整文门禁、安全切点流式守卫与落盘一致**：交付正文默认整文缓冲过滤；确需边生成边流式下发时，由有状态的 `StreamTextGuard` 在**安全切点（空白/标点边界）**上跨片窗口扫描（彻底杜绝敏感表名被切成 `fqz_` + `fymx_test` 两片逐片脱敏漏网）；历史落盘只认 `gate.delivered_answer`，堵死历史接口旁路泄露。

---

## 模块 C：RAG 调优、上下文工程与离线评测（JD 2 · 10–15K / JD 1/4 重点）

### Q9. 企业知识库 RAG 怎么解决“召回不准”和“上下文溢出”？

**高分作答要点**：
1. **解决“召回不准”**：
   - **结构化切分**：按红头文件/法规的章节标题层级语义切分（保留上下文归属），避免硬切截断法条前提条件；
   - **混合检索 + 精排 + 三级向量容灾**：通过 [vector_adapter_factory.py](../app/core/memory/vector_adapter_factory.py) 统一封装 `Milvus / Qdrant / FAISS`——生产态在 [milvus_vector_adapter.py](../app/core/memory/milvus_vector_adapter.py) 采用 `dense_vector (HNSW)` + `sparse_vector (SPARSE_INVERTED_INDEX)` 双路 `AnnSearchRequest` + `RRFRanker` 混合召回（应用侧亦支持 [rag_fusion_ranker.py](../app/core/rag/rag_fusion_ranker.py) 的 `BM25 + RRF`），超采候选后接 `Cross-Encoder`（`BAAI/bge-reranker-v2-m3`）精排并设 **0.5s 硬超时降级**；远端向量库不可用时自动回退本地 `FAISS`；
   - **模糊查询增强 + 多级缓存**：高频规则走 Redis 多级缓存与经验库（响应从 `800ms` 降至 `<200ms`），未命中缓存的口语化模糊查询引入 **HyDE**（假设文档检索）提升召回（+25%）。
2. **解决“上下文溢出”**：
   - **GSSC 上下文工程**：按预算装配必要上下文（Gather / Select / Structure / Compress）；
   - **大结果集专项截断**：ClickHouse 返回大量明细时，截断冗余明细并在首行保留确定性汇总统计锚点；
   - **长对话压缩**：通过 `turn_history_compactor` 与 `rolling_summary` 脱水历史轮次，同时保留跨厂商推理协议所需的 `reasoning_content` 等关键字段。

---

### Q10. 如何证明你的 Agent 不是“Demo 级”？可观测与离线评测体系怎么建？

**高分作答要点**：
1. **全链路可观测**：接入 LangSmith / 结构化追踪，记录每个节点的输入输出、SQL 演进、耗时分布、Token 成本与多模型健康探活/熔断状态。
2. **分层离线评测矩阵（控制成本 + 防止回归）**：
   - **零 LLM 成本快速门禁**（每次提交必跑）：`fuzzy`（意图路由）、`rules`（SQL 模板激活）、`refusal`（注入与越权拦截）、`egress`（出站隔离守卫）、`redteam`（红队预拦截）以及 `code_quality_audit.py`；
   - **LLM-as-Judge 端到端基准**（发版/策略迭代跑）：基于 DeepEval + ClickHouse 物理直查真值（`verify_comprehensive_ground_truth.py`），从忠实度、数值精度、证据链完整度、SQL 正确性、政策合规性等维度量化评分；
   - **零 LLM 的 DAG 工具轨迹评分与三态裁判校准**（[app/core/evaluation/](../app/core/evaluation/)）：工具调用轨迹不按死板线性列表比对，而是按有向无环图（DAG）校验前置数据依赖边、允许独立分支并行乱序并拦截禁用工具；自动裁判支持 `PASS / FAIL / ABSTAIN`（证据不足时拒识转人工而非强行盲猜），并在 `good / bad / boundary` 校准切片上持续核算人机一致率与 Cohen's $\kappa$；
   - **基线诚信铁律**：对比前后指标严格基于同源测试集真值，并在 `artifacts/eval_runs/` 记录 prompt hash 与快照，指标下降可直接 `diff` 定位是哪段 Prompt 或规则改坏的。

---

## 模块 D：Skill/MCP 封装与 Java/Python 跨栈集成（JD 3 / JD 1/4 加分项）

### Q11. Skill、MCP 和普通 Function Calling 有什么区别？如何做权限与复用设计？

**高分作答要点**：
1. **三层定位区别**：
   - **Function Calling**：单个模型会话内的局部工具调用协议（绑定在某次 Prompt/API 请求里）；
   - **MCP（Model Context Protocol）**：标准化的“USB-C 接口”，把数据源/工具能力独立成 Server，实现跨客户端、跨框架（Cursor、Claude、自研 Agent）即插即用；
   - **Skill（如 `SKILL.md` + 工具脚本）**：**“知识规程 + 工具组合”的可复用能力包**，不仅提供工具，还告诉 Agent *什么时候用、按什么步骤用、有哪些红线*。
2. **本项目的真实代码落地边界（实事求是，防追问踩坑）**：
   - **协议适配层（已落地）**：在 [app/core/tool_engine/adapters.py](../app/core/tool_engine/adapters.py) 与 [engine.py](../app/core/tool_engine/engine.py) 中实现了 `OpenAIToolAdapter` + `MCPToolAdapter` 双协议方言转换（`ToolEngine.export_tools(dialect="openai" | "mcp")` 与 `parse_mcp_call()`），将 Pydantic 工具模型统一导出为 MCP 标准 `inputSchema` 并解析为 `ToolCallRequest`（注：当前为进程内协议适配接缝，若需暴露为独立进程外 stdio/Streamable-HTTP MCP Server，在此接缝外包一层 JSON-RPC 传输壳即可）；
   - **项目级 Skill（已落地）**：在 `.agents/skills/` 下封装 `argus-dev-tools` 与 `argus-runbook`，绑定只读优先、内置输出截断的 [tools/dev_toolkit.py](../tools/dev_toolkit.py)；
   - **权限隔离**：通过租户/用户上下文隔离数据访问范围，高危操作加确定性门禁与独立单测回归。

---

### Q12. Python AI Agent 如何无缝集成到企业现有的 Java 微服务架构中？

> **高频连环追问**：到底是 Java 调 Python 还是 Python 调 Java？用的 HTTP 还是 RPC？如果要通过 `@tool` 反向调 Java 能力怎么落地？

**高分作答要点（分清“本仓库真实单向现状”与“Tool 反向调 Java 标准设计”，发挥双栈优势）**：

1. **本项目的真实跨栈现状（面试必先讲准方向，防踩坑）**：
   - **调用方向与协议**：是**上游 Java 网关（鉴权后）通过 `HTTP + SSE` 单向调用 Python**（[app/api/routes/chat.py](../app/api/routes/chat.py) 的 `POST /agent/chat`，内置 `X-Stream-Id` 断线续传缓冲 `stream_replay_buffer`），**没有任何业务 Dubbo / gRPC**，Python 源码中也无反向调 Java 接口的代码。
   - **为什么选 `HTTP + SSE` 而不用 Dubbo / gRPC**：① Agent 推理耗时十余秒，核心诉求是流式推送阶段状态与报告，`text/event-stream` 可经 Nginx / Spring Cloud Gateway 原生流式透传直达浏览器，而 Dubbo 对 Python 生态弱、gRPC 到浏览器需网关做协议转换；② **读写物理分离 + OLAP 直查**——Java 网关通过 Header 透传 `X-User-Id` 与 `X-Tenant-Id`，Python 拿到后由 `sqlglot` AST 强制向每条 SQL 注入统筹区 `admdvs` 隔离条件，直连 ClickHouse / Milvus / Neo4j / Redis 做纯只读取证（避免绕回 Java 拉取几万行结算明细打爆 JVM 与网络序列化），真正的立案审批写库事务仍留在 Java 主系统。

2. **高频延伸追问：若业务演进需要 Python Agent 通过 `@tool` 主动调 Java 能力，怎么落地？**
   - **通信协议与微服务寻址（90% 直接走内网 HTTP，绝非硬编码单机 IP）**：
     1. **常规业务接口（首选）**：Python 用全局复用的 `httpx.AsyncClient` 直接发 HTTP 给 **Spring Cloud Gateway 内网网关**（继续由网关接 Nacos 完成服务发现、负载均衡、RBAC 与限流）或 **K8s 内部 Service DNS**（传统虚机无网关时才用 `nacos-sdk-python` 订阅实例列表本地轮询发 HTTP）；
     2. **超高频低延迟内部算子**：单次推理需调数十次时，用 `.proto` 生成双端桩代码走异步 **`gRPC (grpc.aio)`**；
     3. **长耗时 / 削峰写操作**：投递 **RabbitMQ / Kafka** 异步消费，或调 Java 异步提交接口立刻拿回 `jobId`（`<100ms`），绝不在 Tool 里同步 `await` 卡死数分钟；
     4. **AI 原生演进**：Java 侧用 **Spring AI MCP Server** 暴露工具，Python 端动态挂载 Schema。
   - **Python `@tool` 调 Java 必须配齐的 4 道工程硬护栏**：
     1. **全异步连接池**：全局复用 `httpx.AsyncClient`（严禁在 FastAPI `async` 链路用同步 `requests` 阻塞事件循环）；
     2. **业务参数与安全身份物理隔离（防越权）**：Pydantic `args_schema` **只暴露业务参数给 LLM**；`tenant_id / user_id / trace_id` 绝不让大模型填，统一在工具函数内从 [context.py](../app/core/context/context.py) 的 `ContextVar` 旁路强注入 HTTP Header，确保用当前真实用户权限调 Java（防 Prompt 注入越权）；
     3. **确定性幂等键 + 写操作 HITL**：自动注入 `X-Idempotency-Key: sha256(tenant:user:tool:args)` 防止 LLM 重试导致 Java 重复建单；写操作结合 LangGraph `Checkpointer + interrupt` 先挂起由人工点确认后再发请求；
     4. **软容错与响应瘦身**：Java 业务校验拒绝或超时统一 `return "⚠️ ..."` 可读文本进 `ToolMessage`（不裸 `raise` 炸断整条 SSE 流），并剥离 Java `Result<VO>` 冗余字段防撑爆 Context 窗口。

   ```python
   # 标准落地骨架（业务参数归 Pydantic Schema，安全头与幂等键归 ContextVar 旁路强注入）
   class CreateAuditCaseArgs(BaseModel):
       hosp_code: str = Field(..., description="涉案定点机构编码")
       suspect_amount: float = Field(..., gt=0, description="确定性核算涉案金额")
       summary: str = Field(..., max_length=500, description="违规事实摘要")

   @tool("submit_audit_case_to_java", args_schema=CreateAuditCaseArgs)
   async def submit_audit_case_to_java(hosp_code: str, suspect_amount: float, summary: str) -> str:
       tenant_id, user_id = tenant_context.get() or "", user_context.get() or ""
       idem_key = hashlib.sha256(f"{tenant_id}:{user_id}:{hosp_code}:{suspect_amount:.2f}".encode()).hexdigest()[:32]
       headers = {"X-Tenant-Id": tenant_id, "X-User-Id": user_id, "X-Idempotency-Key": idem_key}
       try:
           resp = await _java_client().post("/internal/api/v1/audit-cases", json={
               "hospCode": hosp_code, "suspectAmount": suspect_amount, "summary": summary,
           }, headers=headers)
           body = resp.raise_for_status().json()
       except httpx.HTTPError as exc:
           return f"⚠️ [立案服务暂不可用] {exc}（请勿盲目重试）"
       if body.get("code") != 200:
           return f"⚠️ [立案被拒绝] {body.get('msg', '业务校验未通过')}"
       data = body.get("data") or {}
       return f"✅ 已创建稽核工单：{data.get('caseNo')}（状态：{data.get('status')}）"
   ```
