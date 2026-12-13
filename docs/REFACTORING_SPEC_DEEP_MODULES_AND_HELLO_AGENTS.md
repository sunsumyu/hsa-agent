# HSA 智能审计系统重构设计规约 (DDD & TDD 架构驱动)
## —— 融合 Matt Pocock 深模块设计哲学与 Hello-Agents (v0.2.8) 上下文工程规范

> [!NOTE]
> **历史演进规格说明（核心已落地）**：本规约中涉及的组件现行位置与签名已演进为：`domains/hsa/configs/prompts/coder.yaml`、`SchemaRegistry`（`app/core/schemas.py`）、`SceneTableSelector`（`app/core/scene_table_selector.py`）、`SchemaGrounder`（`app/core/tool_engine/grounder.py`）、`SchemaManager`（`domains/hsa/skills/schema/schema_manager.py`）以及 `SQLGuardian.validate_sql(sql, tenant_id=None, expected_table=None)`（抛出 `SecurityViolationError`）；对应单元测试见 `tests/unit/test_refactoring_deep_modules_and_tdd.py`。

- **版本**: V220.0-PROD-SPEC-EXTENDED
- **编写日期**: 2026-10-08
- **责任主体**: Argus Agent 核心架构组
- **驱动方法**: 文档驱动开发 (DDD) + 测试驱动开发 (TDD) + 对抗式代码审查契约

---

## 一、 背景与痛点根因分析 (Problem Statement & Root Cause)

在全新 10 维盲测套件（`QA-BLIND-01` ~ `QA-BLIND-10`）的真实物理环境对账中，虽然 7 个场景（QA-BLIND-02/03/04/05/06/09/10）实现了 100% 的召回率与 F1 分数，但剩余 3 个用例暴露了**致命的架构性低召回与任务中断问题**：

### 1. 物理断面与现场证据
1. **QA-BLIND-01（男性结算妇科专属药品）：召回率仅 16.06% (741 / 4,613)**
   - **现象**：ClickHouse 底层物理真实违规记录为 4,613 条，但 Coder 生成的 SQL 末尾被硬编码了 `LIMIT 1000`，且附加了年份截断，导致 3,872 条真实涉案数据被直接丢弃。
   - **根因发现**：在 `prompts/coder.yaml` 第 72 行存在历史投毒指令：
     `"缩小查询域：强制加 LIMIT 100。放弃在主 SQL 中进行大范围的表关联和全量扫描。强制使用精准的时间切片（如 setl_time 限定在极短周期）或针对特定科室/医生抽样。"`
     该指令直接诱导 LLM 自毁召回率。
2. **QA-BLIND-07（定点医药机构资质名录普查）：召回率 0.0% (0 / 587)**
   - **现象**：Coder 生成了 `SELECT ... FROM yyjg_zzml WHERE ddzt = '正常'`。ClickHouse 根本不存在 `yyjg_zzml` 这张表（真实表为 `fqz_all_yy_yd`）。
   - **根因**：表名选择器（`scene_table_selector.py`）采用弱字符正则匹配，未能将资质名录映射到物理主表，且 `prompts/coder.yaml` 物理表清单只列了 `fqz_all_yy_yd_1`，遗漏了 `fqz_all_yy_yd`，导致 Coder 在无明确物理表上下文时凭空捏造表名。
3. **QA-BLIND-08（全国医保标准行政区划代码字典层级）：召回率 0.0% (0 / 4,294)**
   - **现象**：Coder 生成了探查系统元数据的 SQL：`SELECT name FROM system.tables WHERE name LIKE '%division%' OR name LIKE '%region%'`。
   - **根因**：系统向 Coder 泄露了“猜表名”的底层技术职责。同时，`scene_table_selector.py` 第 183 行误将列名硬编码为 `admdvs_code`（实际物理列名为 `admdvs`），导致提示词误导。
4. **全链路的“鸵鸟假合规”（Fail-Silent Ostrich Fallacy）**
   - **现象**：当 SQL 执行因表名不存在报错时，流水线触发了“受限核查逃生舱”，Reporter 随后编造了一篇“穿透扫描 0 行，违规记录 0 条，系统高度合规”的虚假公文。

---

## 二、 核心设计哲学与架构标准 (Design Philosophy)

### 1. Matt Pocock 软件设计哲学（深模块与确定性架构）
- **Deep Modules（深模块原则）**：
  > *“模块的接口应当尽可能窄而简单，而其实现应当深厚，将复杂性、防御逻辑与脏活完全封装在内部。”*
  - **现状痛点**：Coder 还要写 SQL 去探查 `system.tables`，这是典型的**浅模块（Shallow Module）与泄露抽象（Leaky Abstraction）**。
  - **改造标准**：Coder 的输入必须是结构清晰的任务描述与精准的 Schema 契约，元数据匹配脏活 100% 由底层深模块完成。
- **Deterministic Seams（确定性接缝）**：
  - 核心物理表（明细表、结算表、区划表、机构表、药品表）是完全确定性的静态事实。
  - **绝对不允许让概率性大模型去猜测确定性的静态事实**。所有语义实体到物理表的映射必须在进入 LLM 之前通过确定性规则锁定。
- **Make Impossible States Unrepresentable & Fail-Closed**：
  - 杜绝“假合规”。SQL 执行失败就是物理故障，系统必须 **Fail Fast, Fail Loudly**，严禁 Reporter 伪造合规结论。

### 2. 《Hello-Agents》(Datawhale v0.2.8) 上下文工程规范
- **GSSC 统一流水线 (Gather-Select-Structure-Compress)**：
  - 严禁向模型输入冗余且无序的 Raw Dump，严防**上下文腐蚀（Context Rot）**。
  - 严格划定 6 个标准化画布分区：`[Role & Policies]`、`[Task]`、`[State]`、`[Evidence/Schema]`、`[Context]`、`[Output]`。
- **JIT (Just-In-Time) 及时上下文**：
  - 前置只注入与当前意图 100% 相关的目标表 DDL，不一次性塞入全部无关宽表字段。
- **干净上下文的专长子代理（Clean-Context Sub-Agents）**：
  - 各专长角色（Coder、Critic、Reporter）拥有独立精简的上下文，子任务完成后仅透传凝练的数据证据包（Data Evidence Pack）。

---

## 三、 详细数据契约与接口设计 (Detailed Interfaces & Data Contracts)

### 1. `PhysicalSchemaRegistry` 核心契约
```python
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

@dataclass(frozen=True)
class TableSchemaContract:
    table_name: str
    description: str
    primary_keys: List[str]
    core_columns: Dict[str, str]  # 列名 -> 业务语义与类型
    join_keys: Dict[str, str]     # 关联其他表的公共键 (e.g., "fixmedins_code")
    common_filters: List[str]     # 业务常用的过滤条件 (e.g., "vali_flag = '1'")

class PhysicalSchemaRegistry:
    """确定性表结构注册中心（深模块，窄接口）"""
    
    def get_table_contract(self, table_name: str) -> Optional[TableSchemaContract]:
        """获取单个物理表的标准契约"""
        ...
        
    def resolve_target_tables(self, task_intent: str) -> List[TableSchemaContract]:
        """根据自然语言意图确定性解析目标物理表，绝不依赖 LLM 猜测"""
        ...
        
    def format_jit_ddl(self, contracts: List[TableSchemaContract]) -> str:
        """生成高信号密度、零噪音的 JIT DDL 注入块"""
        ...
        
    def get_column_alias_map(self, table_name: str) -> Dict[str, str]:
        """防止模型混淆类似字段（如 admdvs vs admdvs_code, fixmedins_code vs org_code）"""
        ...
```

### 2. `SQLGuardian` 静态断言契约
```python
class DeterministicValidationError(Exception):
    """确定性语法断言阻断异常"""
    pass

class SQLGuardian:
    """SQL 静态断言守卫（确定性接缝）"""
    
    ALLOWED_TABLES: Set[str] = {
        "fqz_fymx_test",
        "fqz_gz_jzsj_all_ql",
        "fqz_admdvs",
        "fqz_all_yy_yd",
        "fqz_drug_mcs_info_list",
    }
    
    @classmethod
    def validate_sql(cls, sql: str, task_type: str = "aggregation") -> None:
        """
        断言规则：
        1. 白名单表名：FROM 与 JOIN 的表必须在物理白名单中，命中虚构表（如 yyjg_zzml）直接拒绝。
        2. 全量统计禁止 LIMIT：当 task_type in ("aggregation", "census", "audit_all") 时，
           若 AST 包含 LIMIT 语句，直接抛出 DeterministicValidationError。
        3. 严禁探测元数据：禁止包含 system.tables 或 information_schema。
        """
        ...
```

### 3. Prompt 清洗标准 (Sanitization Spec)
- **目标文件**: `prompts/coder.yaml`
- **必须清除的投毒内容**:
  1. 彻底删除第 72 行及其关联的“缩小查询域：强制加 LIMIT 100。放弃在主 SQL 中进行大范围的表关联和全量扫描。强制使用精准的时间切片...”
  2. 彻底删除任何诱导模型进行抽样测试的误导性提示。
- **必须注入的硬红线**:
  1. 表名清单增加 `fqz_admdvs`（医保标准行政区划代码字典表）和 `fqz_all_yy_yd`（定点医药机构名录表）。
  2. 注入政策约束：“【零容忍红线】医保基金全量审计与普查任务严禁添加 LIMIT 子句，必须进行全量数据穿透统计！”

---

## 四、 测试驱动重构规范 (TDD Specification & Red-Green Matrix)

**开发准则**：严禁形式主义绿灯。必须先通过**明确的断言让测试在未修复状态下失败（红灯 Red）**，证明测试能够真实捕获物理缺陷；再编写最小代码修复，验证测试真实变绿（Green）。

### 1. 核心红灯测试矩阵
| 测试套件 (Test Suite) | 测试用例 (Test Case) | 验证缺陷 (Red 目标) | 预期通过表现 (Green 目标) |
| :--- | :--- | :--- | :--- |
| `TestSceneTableSelectorResolution` | `test_admdvs_enforcement_hint_uses_exact_column_names` | 捕获旧代码将区划代码误写为 `admdvs_code` | 修正为物理字段 `admdvs` 且提示中绝不出现虚构字段 |
| `TestPromptSanitizationContracts` | `test_coder_prompt_has_no_poisonous_limit_instruction` | 捕获 `prompts/coder.yaml` 中的强制加 LIMIT 100 投毒词 | 断言 `LIMIT 100` 与 `放弃在主 SQL` 不存在 |
| `TestPromptSanitizationContracts` | `test_coder_prompt_includes_all_core_physical_tables` | 捕获缺少 `fqz_admdvs` 和 `fqz_all_yy_yd` 的缺陷 | 断言 5 大核心表均在系统表清单中呈现 |
| `TestSQLGuardianEnforcement` | `test_rejects_limit_in_census_task` | 验证包含 LIMIT 1000 的全量统计 SQL 会被拦截 | 抛出 `DeterministicValidationError` |
| `TestSQLGuardianEnforcement` | `test_rejects_hallucinated_table` | 验证包含 `yyjg_zzml` 的虚构 SQL 会被拦截 | 抛出 `DeterministicValidationError` |
| `TestFailClosedIntegrity` | `test_fail_closed_prevents_fake_compliance` | 验证底层报错时绝不会生成“未检出违规”的假合规公文 | 抛出异常或明确返回执行失败诊断包 |

---

## 五、 分阶段推进路线 (Step-by-Step Implementation)

1. **Step 1 (Red 验证)**:
   - 运行现有的及新增的 TDD 单元测试，记录物理失败日志并向用户呈报。
2. **Step 2 (Prompt 清洗与修复)**:
   - 清洗 `prompts/coder.yaml` 投毒指令，注入完整 5 表元数据。
   - 修复 `app/core/scene_table_selector.py` 字段映射错误。
3. **Step 3 (Green 验证)**:
   - 重新运行单元测试，见证从 Red 到 Green 的转变。
4. **Step 4 (3 大核心用例端到端回归)**:
   - 运行 QA-BLIND-01、QA-BLIND-07、QA-BLIND-08 单例物理回归。
   - 呈报召回数与物理 SQL。
5. **Step 5 (全量 10 维盲测回归)**:
   - 跑全量 10 维基准测试，更新基准大盘数据。
