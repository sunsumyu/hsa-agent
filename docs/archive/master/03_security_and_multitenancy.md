# HSA-Agent 安全防御、多租户隔离与数据合规设计说明书

> 本文档详细阐述了 HSA-Agent 医疗/医保审计智能体架构中的 SQL 安全防御（SQLGuardian）、多租户数据隔离与隐私脱敏防护（PII Scrubbing）的设计与实现细节。

---

## 1. 设计原则

医保审计属于高度敏感的国家基础设施领域，系统设计遵循以下核心安全隔离原则：

1. **协程级上下文绝对隔离**：租户上下文在高并发异步执行时不发生交叉、不产生串线。
2. **AST 级 SQL 强制拦截与重写**：严禁大模型生成越权查询，在 ClickHouse 物理执行前通过编译层自动补全审计边界。
3. **记忆分片与物理边界路由**：租户的历史交互与语义缓存需物理分流存储，绝不发生跨租户知识污染。
4. **主动无害化脱敏**：在任何信息进入记忆落库前，执行本地的强正则不可逆脱敏，确保 PHI/PII 绝对安全。

---

## 2. 总体多租户架构图

```mermaid
graph TD
    Client[客户端请求 HTTP Header: X-Session-Id / Tenant-ID] --> Gateway[API Gateway / FastRouter]
    Gateway --> Context[tenant_context: ContextVar 协程隔离]
    Context --> AgentGraph[Agent Graph / LangGraph 推演网络]

    subgraph "Logical Database Zone - 逻辑数据库层隔离"
        AgentGraph --> SQLTools[execute_audit_sql 审计工具]
        SQLTools --> SQLGuardian[SQLGuardian SQL安全哨兵]
        SQLGuardian --> AST[sqlglot AST 注入与层级过滤]
        AST --> clickhouse[(ClickHouse 生产数据库)]
    end

    subgraph "Memory Sharding Zone - 多级记忆分片与脱敏"
        AgentGraph --> MemHub[MemoryHub 统一记忆中枢]
        MemHub --> PII[PII Scrubbing: 个人隐私不可逆脱敏]
        PII --> Routing{存储路由网关}
        Routing -->|LOCAL 本地模式| LocalStorage[(SQLite & FAISS Shards<br>data/memory_v4/tenants/tenant_id)]
        Routing -->|ENTERPRISE 生产模式| EntStorage[分布式存储集群]
        EntStorage -->|Shard-by-Tenant| Milvus[(Milvus 租户物理表<br>hsa_memory_{tenant_id})]
        EntStorage -->|Row-Level Security| Postgres[(PostgreSQL RLS)]
    end
```

---

## 3. 三大核心隔离支柱

### 支柱一：协程安全执行上下文（`tenant_context`）

* **物理模块**：`app/core/context.py`
* **核心技术**：利用 Python 内置的 `contextvars.ContextVar`，为高并发异步协程环境提供隔离。

```python
from contextvars import ContextVar
from typing import Optional

# 租户 ID 上下文（通常为统筹区编码，如 AAA027）
tenant_context: ContextVar[Optional[str]] = ContextVar("tenant_id", default=None)

# 链路追踪 ID 上下文
trace_context: ContextVar[Optional[str]] = ContextVar("trace_id", default=None)
```

公共法规建库时，显示声明高权限全局标识：
```python
from app.core.context import tenant_context
tenant_context.set("SYSTEM_GLOBAL")
```

---

### 支柱二：SQL 引擎 AST 级逻辑隔离与层级过滤

* **物理模块**：`app/security.py` 与 `app/tools.py`
* **核心技术**：基于 `sqlglot` ClickHouse 方言解析器，直接在 AST 树级别注入安全防线。

#### 2.1 DML 非法操作拦截
```python
import sqlglot
from sqlglot import exp

ast = sqlglot.parse_one(sql_text)
if any(ast.find_all((exp.Delete, exp.Update, exp.Drop, exp.Truncate))):
    raise SecurityViolationError("物理安全拦截：检测到非 SELECT 语句")
```

#### 2.2 字段幻觉真理对撞与纠错
```python
for column_node in ast.find_all(exp.Column):
    col_name = column_node.name.lower()
    if not schema_manager.has_column(table_name, col_name):
        # 模糊匹配业务同义词（如将捏造的 "fee" 纠正为物理列 "medfee_sumamt"）
        correct_col = field_kg.suggest_synonym(col_name)
        if correct_col:
            column_node.set("this", exp.to_identifier(correct_col))
        else:
            raise SecurityViolationError(f"未知的物理列: {col_name}")
```

#### 2.3 自动注入统筹区分区（`AAA027`）
```python
@staticmethod
def _inject_tenant_isolation(expression: exp.Expression, tenant_id: str) -> exp.Expression:
    where_clause = expression.find(exp.Where)
    where_str = str(where_clause).upper() if where_clause else ""

    # 如果已存在 AAA027 过滤则跳过，避免冗余
    if "AAA027" in where_str or "ADMIN_DIVISION" in where_str:
        return expression

    if isinstance(expression, exp.Select):
        return expression.where(f"aaa027 = '{tenant_id}'", append=True)

    return expression
```

#### 2.4 行政层级感知隔离（Administrative Hierarchy Isolation）
不同权限的审计官隶属于地市级或区县级，通过 `tenant_id` 前缀计算行政分级视图：
```python
t_id = tenant_context.get()

if t_id and "FROM" in safe_sql_upper:
    filter_clause = ""
    if t_id.startswith("DIST_"):
        # 区县级：精确匹配行政区划代码
        filter_clause = f"admdvs = '{t_id.split('_')[1]}'"
    elif t_id.startswith("CITY_"):
        # 地市级：前缀模糊匹配所有下辖区县（例如上海市 3101%）
        city_prefix = t_id.split('_')[1][:4]
        filter_clause = f"admdvs LIKE '{city_prefix}%'"

    if filter_clause and "admdvs" not in safe_sql_upper:
        if "WHERE" in safe_sql_upper:
            safe_sql = safe_sql.replace("WHERE", f"WHERE {filter_clause} AND", 1)
        else:
            match = re.search(r"(\s+GROUP\s+BY|\s+ORDER\s+BY|\s+LIMIT|;|$)", safe_sql, re.IGNORECASE)
            pos = match.start()
            safe_sql = safe_sql[:pos] + f" WHERE {filter_clause}" + safe_sql[pos:]
```

---

### 支柱三：多级记忆的物理分片与隐私屏障

* **物理模块**：`app/core/memory/manager.py` 与 `app/core/memory/storage/enterprise.py`

#### 3.1 物理存储路由网关
```python
def _get_tenant_storage(self, tenant_id: str) -> Dict[str, Any]:
    mode = getattr(settings, "memory_mode", "LOCAL").upper()

    # ENTERPRISE 模式：使用具备分片能力的全局集群句柄
    if mode == "ENTERPRISE":
        return {"vector": self.vector_storage, "relational": self.relational_storage}

    # LOCAL 模式：按租户独立目录分片存储
    if tenant_id not in self.storage_pool:
        base_path = f"data/memory_v4/tenants/{tenant_id}"
        os.makedirs(base_path, exist_ok=True)
        self.storage_pool[tenant_id] = {
            "vector": VectorStorage(storage_dir=f"{base_path}/vector"),
            "relational": RelationalStorage(db_path=f"{base_path}/episodic.db")
        }
    return self.storage_pool[tenant_id]
```

#### 3.2 分布式集群下的隔离机制
* **向量检索（Milvus Shard）**：`DistributedVectorStorage` 按租户分组，动态写入 `hsa_memory_{tenant_id}` 专属物理 Collection，检索时也只路由至当前租户分片表。
* **关系存储（PostgreSQL RLS）**：在 `DistributedRelationalStorage` 中，数据库连接池基于会话设置租户变量，配合 PostgreSQL 行级安全（RLS）策略限制行读取，确保不跨租户泄露。

---

## 4. 全局数据安全与合规防御设施

### 4.1 本地 PII 不可逆脱敏清洗引擎

该清洗算法基于本地正则匹配，不需要上送公网大模型，具备高度安全合规性：

```python
def _mask_sensitive_data(self, text: str) -> str:
    if not text: return ""

    # 1. 身份证号 (15/18位): 保留前6后2
    text = re.sub(r'\b\d{6}\d{7,10}[\dX]\b',
                  lambda m: m.group()[:6] + '********' + m.group()[-2:], text)

    # 2. 手机号: 保留前3后4
    text = re.sub(r'\b1[3-9]\d{9}\b',
                  lambda m: m.group()[:3] + '****' + m.group()[-4:], text)

    # 3. 银行卡/医保卡 (16-19位): 仅保留后4位
    text = re.sub(r'\b\d{12,15}(\d{4})\b', r'**** **** **** \1', text)

    # 4. 电子邮件: 掩码用户名
    text = re.sub(r'([a-zA-Z0-9_.+-])+[a-zA-Z0-9]@', r'****@', text)

    # 5. 疑似患者/医生姓名 (匹配"患者XXX"或"姓名：XXX")
    text = re.sub(r'(患者|姓名|医生)[:：]\s*([\u4e00-\u9fa5]{1})[\u4e00-\u9fa5]{1,2}',
                  r'\1: \2**', text)

    return text
```

### 4.2 高并发分布式写互斥锁

通过 Redis 建立租户级别的分布式互斥写锁，防止多协程并发写入导致 SQLite 锁死或 Milvus 索引脏写：

```python
lock_key = f"memory:write:{t_id}"

with redis_manager.dist_lock(lock_key, timeout=20) as acquired:
    if not acquired:
        logger.warning(f"⚠️ [MemoryHub] 获取租户 {t_id} 写入锁失败，任务将重新入队。")
        return
    # 执行物理落库流程 ...
```

---
*最新更新时间：2026-05-19*
