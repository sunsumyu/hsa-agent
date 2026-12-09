# 🏆 HSA-Agent 医疗审计系统：面试核心技术与从零到一实现全指南

本指南专为硬核技术面试与系统级重构设计，旨在从“底层物理代码实现”和“从零到一工程落地路线”两个维度，深度解析 HSA-Agent 医疗审计智能体中最具技术竞争力的架构设计。

---

## 🗺️ 第一部分：系统整体架构与状态机

HSA-Agent 的核心是基于 **LangGraph** 构建的多智能体有向无环图（DAG）状态机。整个业务流转高度依赖结构化的 `AuditState` 上下文。

### 1.1 核心状态流转与拓扑图

```text
[PLANNER] --> [SQLEXEC] (Coder) <----> [CRITIC] (Reflection/Self-Heal)
                  |
                  |-- (High Risk / Failures) --> [HUMAN_APPROVAL] (HITL)
                  |
             (Success)
                  |
                  v
           [CONSOLIDATOR] --> [REPORTER] --> END
```

### 1.2 统一状态上下文 `AuditState`
在整个执行周期内，状态机在各个 Node 之间传递 `AuditState` 对象：
```python
class AuditState(TypedDict):
    messages: Sequence[BaseMessage]        # 历史对话上下文 (带有自动裁剪防溢出)
    tasks: List[str]                       # 由 Planner 拆解的子任务列表
    sql_query: str                         # 当前执行的物理 SQL
    sql_history: List[str]                 # 完整的 SQL 演进证据链
    raw_data: str                          # 数据库返回的物理事实样本
    structured_report: AuditReport         # 最终的结构化渲染报告
    metadata: Dict[str, Any]               # 元数据 (包含租户ID、路由信息、耗时追踪)
    error_log: str                         # 异常追溯日志
    retry_count: int                       # 错误自愈的重试计数器 (默认上限3次)
    is_awaiting_human: bool                # 触发人机协作门控 (Human-in-the-loop)
    execution_trace: List[str]             # 结构化的执行轨迹链路 (StructuredTracer)
    temp_table: Optional[str]              # 联邦查询侧载产生的临时表指针
```

### 1.3 五大子智能体（Sub-Agents）职责与文件映射

| 智能体名称 | 物理文件路径 | 核心职责 |
| :--- | :--- | :--- |
| **Planner Agent** | `app/planner_agent.py` | **意图强化与任务拆解**：调用 Neo4j 拓宽模糊指令；提取避坑指南（Avoidance Guide）与情景记忆；利用 `FastRouter` 进行规则分流与模型定级（Model Tiering）。 |
| **Coder Agent** | `app/coder_agent.py` | **数据库交互与执行者**：根据规划编写 SQL/Cypher；利用 `schema_injector` 动态拉取表 DDL，调用安全防御网，异步并行执行工具。 |
| **Reflection Agent** | `app/reflection_agent.py` | **自愈诊断专家**：在 Quality Gate 拦截到报错、语义偏离、空数据时接管流转，诊断 Error 并反馈给 Coder 进行自愈重试。 |
| **Consolidator Agent** | `app/consolidator_agent.py` | **经验结晶与进化引擎**：审计成功后，提取成功 SQL 范式写入 Episodic 记忆，将报错记录抽象沉淀为 Avoidance 避坑指南。 |
| **Reporter Agent** | `app/report_renderer.py` | **审计报告渲染与对齐**：撰写符合国家医保审计规范的《核查结论》；通过 `booster` 语义事实对齐校验防幻觉。 |

---

## 🔍 第二部分：面试硬核问答：手撕代码与底层物理实现

> **面试官追问要点**：不听宏观概念，必须讲出具体的第三方库、具体的正则模式、具体的 AST 语法节点，以及代码逻辑流程。

### Q1：大模型生成的 SQL 存在越权、删库和幻觉字段风险，你们具体是怎么在物理层拦截并加固的？
*   **硬核回答**：
    我们绝不直接运行 LLM 生成的 SQL，而是在物理执行前手写了一个 **SQLGuardian** 拦截网，使用 `sqlglot` 库对其进行 **AST（抽象语法树）级解剖**。
*   **具体代码实现细节**：
    1.  **DML 拦截**：
        ```python
        import sqlglot
        from sqlglot import exp

        ast = sqlglot.parse_one(sql_text)
        # 遍历语法树，拦截写、改、删、清空等操作
        if any(ast.find_all((exp.Delete, exp.Update, exp.Drop, exp.Truncate))):
            raise SecurityViolationError("物理安全拦截：检测到非 SELECT 语句")
        ```
    2.  **真理对撞纠错（解决字段幻觉）**：
        ```python
        # 遍历 AST 中所有的 Column 节点
        for column_node in ast.find_all(exp.Column):
            col_name = column_node.name.lower()
            # 校验字段是否存在于物理库中
            if not schema_manager.has_column(table_name, col_name):
                # 模糊匹配业务同义词（如将捏造的 "fee" 纠正为物理列 "medfee_sumamt"）
                correct_col = field_kg.suggest_synonym(col_name)
                if correct_col:
                    column_node.set("this", exp.to_identifier(correct_col)) # AST节点物理替换
                else:
                    raise SecurityViolationError(f"未知的物理列: {col_name}")
        ```
    3.  **零信任多租户行政隔离（动态篡改 SQL）**：
        ```python
        tenant_id = tenant_context.get() # 例如 "CITY_310100" (上海)
        city_prefix = tenant_id.split('_')[1][:4] # "3101"
        filter_clause = f"admdvs LIKE '{city_prefix}%'" # 构造物理行政区划过滤

        sql_upper = sql_text.upper()
        if "WHERE" in sql_upper:
            # 存在 WHERE，在第一个 WHERE 后面直接强行插接
            safe_sql = sql_text.replace("WHERE", f"WHERE {filter_clause} AND", 1)
        else:
            # 不存在 WHERE，正则定位 GROUP BY/ORDER BY/LIMIT 终止词并在其前面插入 WHERE
            match = re.search(r"(\s+GROUP\s+BY|\s+ORDER\s+BY|\s+LIMIT|;|$)", sql_text, re.IGNORECASE)
            pos = match.start()
            safe_sql = sql_text[:pos] + f" WHERE {filter_clause}" + sql_text[pos:]
        ```

---

### Q2：ClickHouse 经常因为 GROUP BY 缺失非聚合字段抛出 Code 215 报错，你们怎么实现自动恢复的？
*   **硬核回答**：
    我们编写了一个基于正则与语法拼接的 **编译期 SQL Healer**。在 `execute_audit_sql` 工具运行异常时原地捕获 215 报错，并动态自愈 SQL 并重试：
*   **具体代码实现细节**：
    ```python
    err_str = str(first_err)
    if "Code: 215" in err_str:
        # 1. 正则匹配报错信息中漏掉的字段
        match = re.search(r"Column\s+'(?:[^']+\.)*([^']+)'\s+is\s+not\s+under\s+aggregate", err_str, re.IGNORECASE)
        if match:
            bad_col = match.group(1) # 如提取出 "medfee_sumamt"
            
            # 2. 正则流式替换，将 bad_col 追加到已有 GROUP BY 块的字段列表末尾
            new_sql = re.sub(
                r'(GROUP\s+BY\s+)(.*?)(\s*(?:HAVING|ORDER\s+BY|LIMIT|;|$))',
                lambda m: f"{m.group(1)}{m.group(2).strip()}, {bad_col}{m.group(3)}",
                sql_text, count=1, flags=re.IGNORECASE | re.DOTALL
            )
            
            # 3. 异步重试新 SQL，若成功则零感返回结果给 Agent
            result = await asyncio.to_thread(client.query, new_sql)
    ```

---

### Q3：关系型数据在 ClickHouse（千万级结算），团伙关系在 Neo4j，你们如何具体实现跨异构数据库联合查询的？
*   **硬核回答**：
    Neo4j 与 ClickHouse 是物理隔离的。我们拒绝将 SQL 与 Cypher 强行嵌套（那会引发灾难级的语法冲突），而是开发了 **“跨库联邦侧载引擎（Graph Sideloader）”**，采取分阶段内存侧载机制：
*   **具体物理步骤**：
    1.  **图谱探测**：首先向 Neo4j 下发 Cypher 语句，找出有共同关联嫌疑节点（如共享手机号）的患者 `psn_no` 列表。
    2.  **动态表生成与 Insert**：
        ```python
        # 生成唯一防冲突的 8 位临时表名
        batch_id = hashlib.md5(f"{time.time()}_{len(ids)}".encode()).hexdigest()[:8]
        temp_table = f"fqz_temp_sl_{batch_id}" # 比如 fqz_temp_sl_a8b9c1d2
        
        # 在 ClickHouse 中直接创建一个极速的 Memory 引擎临时表
        ch_client.command(f"CREATE TABLE IF NOT EXISTS {temp_table} (id String) ENGINE = Memory")
        # 批量 Insert 将 Neo4j 中捞出来的嫌疑人 ID 注入该临时表
        ch_client.insert(temp_table, [[x] for x in ids], column_names=['id'])
        ```
    3.  **内存对撞**：将 `temp_table` 的表名返回给 Coder Agent。Coder 收到后，编写标准 SQL 执行高速 `INNER JOIN`，直接拉出这些嫌疑人在结算大表中的消费明细：
        ```sql
        SELECT SUM(medfee_sumamt) FROM fqz_fymx
        INNER JOIN fqz_temp_sl_a8b9c1d2 ON fqz_fymx.psn_no = fqz_temp_sl_a8b9c1d2.id
        ```

---

### Q4：长文档 RAG 写入时，传统的“按字符数硬性截断”会破坏政策条款的完整性，你们是怎么解决的？
*   **硬核回答**：
    我们手写了 **“标题层次大纲栈感知分割算法”** 与 **“CJK 汉字校准估算器”**，保证文本在切块时语义不丢失。
*   **具体代码实现细节**：
    1.  **大纲栈分割**：
        ```python
        heading_stack: List[str] = [] # 大纲树栈
        paragraphs = []
        buf = []

        for line in lines:
            if line.strip().startswith("#"):
                flush_buf() # 先将之前的段落封包输出
                # 根据 # 数量计算当前大纲深度
                level = len(line) - len(line.lstrip('#'))
                title = line.lstrip('#').strip()
                # 栈回退并压入新大纲
                heading_stack = heading_stack[:level-1]
                heading_stack.append(title)
                buf = []
            elif line.strip() == "":
                flush_buf()
            else:
                buf.append(line)
        # 每个切片 Chunk 最终都强制带上 "heading_path": "第三章 > 第一节"
        ```
    2.  **CJK-Aware Token 估算器**：
        ```python
        def approx_token_len(text: str) -> int:
            if not text: return 0
            # 精准筛选中日韩（CJK）文字范围
            zh_count = len([c for c in text if '\u4e00' <= c <= '\u9fff'])
            en_count = len(text) - zh_count
            # 物理加权估算（中文 1.5 倍，英文/数字/标点 0.4 倍）
            return int(zh_count * 1.5 + en_count * 0.4)
        ```

---

## 💾 第三部分：记忆系统：工业级多级存储架构

我们没有采用简单的单路 RAG，而是构建了四层分布式记忆体系，将“向量特征索引”与“业务数据载荷”在物理上进行了解耦：

| 记忆分层 | 物理存储介质 | 存储内容 | 响应时延 |
| :--- | :--- | :--- | :--- |
| **L1 (工作与缓存)** | **Redis** | 存储当前会话状态、高频“金牌无错 SQL”。 | **~1ms** |
| **L2 (语义与情景)** | **FAISS (磁盘)** | 存储历史案例指纹、政策条款（`vector.index`）。 | ~300ms |
| **L3 (笔记与规则)** | **SQLite / Pickle** | 离线持久化存储 `MemoryItem` 原始文本（`metadata.pkl`）。 | ~10ms |
| **L4 (图谱与结构)** | **Neo4j** | 存储物理表关系、医疗本体映射（字段血缘关系）。 | ~50ms |

### 💡 极速检索解耦设计要点
*   **FAISS 库只存向量**：`index.faiss` 中只维护 384 维向量矩阵，以求达到最高的欧氏距离/余弦相似度检索速度，防止大段文本加载至内存导致物理膨胀。
*   **元数据分离存储**：将实际的句子、SQL 载荷序列化保存在 `metadata.pkl` 中。当 FAISS 命中索引 ID 后，再去二级数据库中取出真实载荷。

---

## 🛠️ 第四部分：从零到一实现该项目的“五步实战工程路线图”

如果您需要从 scratch（零基础）重新构建这一套工业级医保审计 Agent，最佳的开发步骤是**自下而上**推进：

```mermaid
graph TD
    M1[第1阶段: 基础设施层] --> M2[第2阶段: SQLGuardian安全拦截]
    M2 --> M3[第3阶段: 多级记忆与RAG]
    M3 --> M4[第4阶段: LangGraph状态机]
    M4 --> M5[第5阶段: 高阶自愈与自适应闭环]
    
    style M1 fill:#f9f,stroke:#333
    style M5 fill:#bbf,stroke:#333
```

### 1. 第一阶段：基础设施与物理执行层 (Day 1 - 3)
*   **第一步**：编写 `app/infra/db_conn.py`，使用 `clickhouse-connect` 建立连接单例，加入 `_sanitize_results` 清洗脱敏中间件，防乱码、防超限爆内存。
*   **第二步**：创建 `configs/all_table_schemas.json`，静态注册所有医保表字段类型和注释，利用 `SchemaManager` 动态加载，作为 Agent 的先验大纲。

### 2. 第二阶段：安全围栏 SQLGuardian (Day 4 - 6)
*   **第一步**：集成 `sqlglot` 库，在 `app/security.py` 中编写语法树解析拦截逻辑，强制阻断 `Delete`/`Drop`。
*   **第二步**：实现多租户行政隔离注入算法，能够在 ClickHouse 大表查询中根据用户角色自动动态补齐 `admdvs = '3101'` 等过滤条件。

### 3. 第三阶段：多级记忆与结构化 RAG (Day 7 - 10)
*   **第一步**：在 `app/core/memory/rag_utils.py` 中写好 Heading 大纲栈划分逻辑与中英 Token 校准计算器。
*   **第二步**：使用 `sentence-transformers` 加载本地 MiniLM 模型，使用 FAISS 编写 `VectorStorage` 的 `add()` 与 `search()` 核心读写逻辑，将 `vector.index` 与 `metadata.pkl` 分离落盘。

### 4. 第四阶段：LangGraph 多智能体状态机编排 (Day 11 - 15)
*   **第一步**：定义 `AuditState` 上下文 TypedDict，规范好 `messages`, `tasks`, `sql_query`, `error_log`, `retry_count` 字段。
*   **第二步**：分别编写 `planner_agent.py`（进行任务规划与 HyDE 查询拓宽）、`coder_agent.py`（SQL生成与并行工具分发）、`reflection_agent.py`（报错诊断）及 `report_renderer.py`（结论公文输出）。
*   **第三步**：在 `app/agent_graph.py` 中使用 `StateGraph(AuditState)` 将节点进行串联，配置好 `retry_count < 3` 时跳转至 `critic` 反射修复的**条件路由边**，编译并导出工作流。

### 5. 第五阶段：高阶自愈与自适应进化 (Day 16 - 20)
*   **第一步**：在 `app/skills/tools.py` 内部为 `execute_audit_sql` 注入 ClickHouse 215 Healer 正则替换逻辑，原地做一次语法自愈。
*   **第二步**：编写 `federated_graph_sideloader` 联邦侧载器，实现 Neo4j 实体 ID 到 ClickHouse 内存 Memory 表的跨库流转。
*   **第三步**：编写 `Consolidator Agent`，在工作流成功结束后提取本次 `<指令-SQL>` 写入 FAISS 情景库，并将 `error_log` 提炼为 Avoidance 避坑指南，以支撑系统的自适应进化。

---
*本文档由 HSA-Agent 核心架构开发与技术审计团队共同编纂 | 最新更新时间：2026-05-19*
