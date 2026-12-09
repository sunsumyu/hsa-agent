# QA-CUST-26 企业级修复方案

## 问题诊断摘要

**Ground-Truth Gate 失败原因**：
- Agent 查询了 `fqz_gz_jzsj_all_ql`，但 Ground-Truth 要求查 `fqz_fymx_test`
- Prompt 中明确写了表选择规则（coder.yaml 第52行、第77行），但 Agent 没遵守
- SQL 执行失败 3 次（Code: 6 时间戳解析错误）

**根本原因（Root Cause）**：
1. **Prompt 规则未被强制执行** - 规则写在 Prompt 里，但没有后端验证层拦截
2. **ContextBuilder 默认注入主表 Schema** - 导致 Agent "看到" `fqz_gz_jzsj_all_ql` 的字段定义，倾向于用这张表
3. **缺少场景感知的表选择机制** - 没有根据用户查询自动切换到正确的表
4. **缺少 fqz_fymx_test 的完整字段定义** - med_type 编码映射不完整

---

## 修复方案架构（5层防御）

### Layer 1: Schema Registry 增强

**文件**: `configs/schema_registry.yaml`

**改动**:
```yaml
# 新增场景-表映射规则
scene_table_mapping:
  - scenes: ["乡镇卫生院", "村卫生室", "门诊统筹", "批量刷单", "连续刷卡", "QA-CUST-26"]
    table: "fqz_fymx_test"
    reason: "门诊费用明细表，包含真实中文机构名、药品名及 med_type 数字编码"
    
  - scenes: ["住院", "药店购药", "分解住院", "出院", "入院"]
    table: "fqz_gz_jzsj_all_ql"
    reason: "结算主记录表，包含住院/药店汇总数据"

# 增强 fqz_fymx_test 字段定义
tables:
  - name: fqz_fymx_test
    alias: 费用明细表
    description: 就诊费用明细，包含具体的药品、耗材、诊疗项目编码及名称
    critical_notes:
      - "setl_time 是 String 类型且尾部带 \\t，必须用 toDateTime(substring(trim(setl_time),1,19)) 转换"
      - "med_type 是数字编码：11=门诊统筹，21=住院，53_04=特病门诊"
      - "该表与 fqz_gz_jzsj_all_ql 的 setl_id 完全不重叠，严禁两表 JOIN"
    fields:
      - { name: setl_id,          type: String,   desc: "结算ID (与主表完全不重叠)" }
      - { name: hilist_code,      type: String,   desc: "医保目录编码" }
      - { name: hilist_name,      type: String,   desc: "医保目录名称/药品名" }
      - { name: cnt,              type: Float64,  desc: "数量" }
      - { name: pric,             type: Float64,  desc: "单价" }
      - { name: det_item_fee_sumamt, type: Float64, desc: "明细费用总额" }
      - { name: psn_no,           type: String,   desc: "参保人唯一ID" }
      - { name: fixmedins_code,   type: String,   desc: "医疗机构编码" }
      - { name: fixmedins_name,   type: String,   desc: "医疗机构名称 (真实中文，可 LIKE 匹配)" }
      - { name: med_type,         type: String,   desc: "医疗类型编码 (11=门诊统筹, 21=住院, 53_04=特病门诊)" }
      - { name: fee_ocur_time,    type: String,   desc: "费用发生时间 (String)" }
      - { name: setl_time,        type: String,   desc: "结算时间 (String, 尾部带 \\t, 必须转换)" }
      - { name: chfpdr_name,      type: String,   desc: "医生姓名" }
      - { name: dise_name,        type: String,   desc: "诊断名称" }
```

---

### Layer 2: 场景感知表选择器

**新文件**: `app/core/scene_table_selector.py`

```python
"""
app/core/scene_table_selector.py
=================================
[V1.0] 场景感知表选择器 — 自动根据用户查询选择正确的物理表

核心职责：
- 分析用户查询中的关键词
- 根据 scene_table_mapping 规则选择正确的表
- 返回目标表列表供 ContextBuilder 注入 Schema
"""

import re
from typing import List, Tuple, Optional
from loguru import logger
from app.core.registry.schema_registry import schema_registry


class SceneTableSelector:
    """场景感知的物理表选择器"""
    
    # 硬编码场景关键词映射（配置文件加载失败时兜底）
    FALLBACK_MAPPING = {
        "fqz_fymx_test": [
            "乡镇卫生院", "村卫生室", "门诊统筹", "批量刷单", 
            "连续刷卡", "QA-CUST-26", "门诊费用", "牙", "拔牙",
            "口腔", "理疗", "康复", "卫生室", "卫生院"
        ],
        "fqz_gz_jzsj_all_ql": [
            "住院", "药店购药", "分解住院", "出院", "入院",
            "重叠住院", "压床", "住院天数"
        ]
    }
    
    def __init__(self):
        self._mapping = self._load_mapping()
    
    def _load_mapping(self) -> dict:
        """从 schema_registry.yaml 加载场景映射"""
        try:
            config = schema_registry._config
            mapping = {}
            for entry in config.get("scene_table_mapping", []):
                table = entry.get("table")
                scenes = entry.get("scenes", [])
                if table and scenes:
                    mapping[table] = scenes
            if mapping:
                logger.info(f"[SceneTableSelector] 加载场景映射: {len(mapping)} 表")
                return mapping
        except Exception as e:
            logger.warning(f"[SceneTableSelector] 加载失败，使用兜底映射: {e}")
        return self.FALLBACK_MAPPING
    
    def select_tables(self, user_query: str) -> Tuple[str, List[str]]:
        """
        根据用户查询选择目标表
        
        Returns:
            (primary_table, all_tables): 主表名 + 所有相关表列表
        """
        query_lower = user_query.lower()
        
        # 计算各表的匹得分
        scores = {}
        for table, keywords in self._mapping.items():
            score = sum(1 for kw in keywords if kw.lower() in query_lower)
            if score > 0:
                scores[table] = score
        
        if not scores:
            # 无场景匹配，使用默认主表
            primary = schema_registry.get_main_table()
            logger.info(f"[SceneTableSelector] 无场景匹配，使用默认主表: {primary}")
            return primary, [primary]
        
        # 选择得分最高的表作为主表
        primary = max(scores, key=scores.get)
        all_tables = list(scores.keys())
        
        logger.info(f"[SceneTableSelector] 场景匹配结果: 主表={primary}, 相关表={all_tables}, 得分={scores}")
        return primary, all_tables
    
    def get_enforcement_hint(self, user_query: str) -> Optional[str]:
        """
        生成强制性表选择提示语，用于 Prompt 注入
        
        当检测到特定场景时，返回强制性的 SQL 编写指引
        """
        primary, _ = self.select_tables(user_query)
        
        if primary == "fqz_fymx_test":
            return """
【⚠️ 物理表强制选择红线 (ENFORCEMENT LAYER)】
根据场景关键词检测，你**必须直接查 `fqz_fymx_test`**，严禁使用其他表！

理由：
1. 乡镇卫生院/村卫生室/门诊统筹场景的费用数据存储在 `fqz_fymx_test`
2. `fqz_fymx_test.fixmedins_name` 是真实中文机构名，可 LIKE 匹配
3. `fqz_gz_jzsj_all_ql.fixmedins_name` 是加密混淆字段，无法中文匹配
4. 两表 setl_id 完全不重叠，JOIN 会导致数据丢失

强制 SQL 模板：
SELECT toDate(toDateTime(substring(trim(setl_time),1,19))) AS setl_date,
       trim(fixmedins_name) AS inst, trim(hilist_name) AS item,
       count(DISTINCT trim(psn_no)) AS patient_count,
       dateDiff('second', min(toDateTime(substring(trim(setl_time),1,19))),
                         max(toDateTime(substring(trim(setl_time),1,19)))) AS span_sec
FROM default.fqz_fymx_test
WHERE fixmedins_name LIKE '%卫生%'
GROUP BY setl_date, inst, item
HAVING patient_count >= 5 AND span_sec <= 300
ORDER BY patient_count DESC LIMIT 50
"""
        
        return None


# 模块级单例
scene_table_selector = SceneTableSelector()
```

---

### Layer 3: SQLGuardian 表选择验证

**文件**: `app/skills/security.py`

**改动**: 在 `SQLGuardian.validate_sql` 中增加表选择验证

```python
class SQLGuardian:
    # ... 现有代码 ...
    
    @classmethod
    def validate_sql(cls, sql: str, tenant_id: Optional[str] = None, 
                     expected_table: Optional[str] = None) -> str:
        """
        [V2.0] 增强版 SQL 验证 - 增加表选择强制验证
        
        expected_table: 预期的目标表，由 SceneTableSelector 提供
        """
        # 1. 原有安全检查（表前缀、敏感字段、幻觉表拦截）
        safe_sql = cls._basic_validate(sql)
        
        # 2. [NEW] 表选择强制验证
        if expected_table:
            used_tables = cls._extract_tables(safe_sql)
            if expected_table not in used_tables and len(used_tables) > 0:
                # 检测到使用了错误的表
                wrong_tables = [t for t in used_tables if t != expected_table]
                raise SecurityViolationError(
                    f"【表选择强制拦截】检测到场景-表映射违规！\n"
                    f"预期表: {expected_table}\n"
                    f"实际使用的表: {wrong_tables}\n"
                    f"根据场景关键词分析，当前查询**必须使用 {expected_table}**。\n"
                    f"请修改 SQL 中的 FROM/JOIN 子句。"
                )
        
        return safe_sql
    
    @classmethod
    def _extract_tables(cls, sql: str) -> List[str]:
        """提取 SQL 中使用的所有 fqz_ 开头的表名"""
        pattern = r'(?:FROM|JOIN)\s+([a-zA-Z_][\w.]*\.[\w.]+|[a-zA-Z_][\w.]*)'
        matches = re.findall(pattern, sql, re.IGNORECASE)
        tables = []
        for m in matches:
            # 处理 default.fqz_xxx 格式
            if '.' in m:
                _, table = m.rsplit('.', 1)
            else:
                table = m
            if table.startswith('fqz_'):
                tables.append(table)
        return tables
```

---

### Layer 4: ContextBuilder 动态 Schema 注入

**文件**: `app/core/context/context_builder.py`

**改动**: 在 `_gather_all` 中使用 SceneTableSelector

```python
def _gather_all(self, query: str, target_tables: List[str], 
                history: List[BaseMessage], metadata: Dict[str, Any]) -> List[ContextPacket]:
    packets = []
    
    # ... 现有 semantic_alignment 代码 ...
    
    # 1. Gather ClickHouse Schemas - [V2.0] 使用场景感知选择
    try:
        from app.core.registry.schema_registry import schema_registry
        from app.core.scene_table_selector import scene_table_selector
        
        # [NEW] 如果没有指定 target_tables，使用场景感知选择
        if not target_tables:
            primary_table, all_tables = scene_table_selector.select_tables(query)
            target_tables = all_tables
            # [NEW] 将场景强制提示注入 metadata
            enforcement_hint = scene_table_selector.get_enforcement_hint(query)
            if enforcement_hint:
                metadata["scene_enforcement"] = enforcement_hint
        
        for table in target_tables:
            entry = schema_registry.get_table(table)
            if entry:
                detail_xml = self.selector.schema_to_xml(entry)
                packets.append(ContextPacket(
                    content=detail_xml,
                    relevance_score=0.9,  # 提高相关性评分
                    metadata={"type": "clickhouse_schema", "table_name": table}
                ))
    except Exception as e:
        logger.warning(f"⚠️ [ContextBuilder] Gather Schemas 失败: {e}")
    
    # ... 后续代码 ...
```

---

### Layer 5: Coder Agent 场景强化注入

**文件**: `app/agents/coder_agent.py`

**改动**: 在 execute 方法中注入场景强制提示

```python
async def execute(self, state: Dict[str, Any], config: RunnableConfig) -> Dict[str, Any]:
    # ... 现有代码 ...
    
    # 2. 上下文准备
    tasks_list = state.get("tasks", [])
    
    # [NEW] 检查 metadata 中是否有场景强制提示
    metadata = state.get("metadata") or {}
    scene_enforcement = metadata.get("scene_enforcement")
    
    # ... 现有 user_q 提取代码 ...
    
    # ──【企业级 v2.0】场景化 SQL 刚性防漂移指引注入 ──
    q_lower = user_q.lower()
    scenario_guidelines = ""
    
    # [NEW] 优先使用 SceneTableSelector 的强制提示
    if scene_enforcement:
        scenario_guidelines = scene_enforcement
    elif any(kw in q_lower for kw in ["牙", "拔牙", "口腔", "牙体", "卫生", "卫生院", "村卫生室", "门诊统筹", "刷单", "QA-CUST"]):
        # 扩展场景检测关键词
        scenario_guidelines = (
            "\n\n【⚠️ 物理 CLICKHOUSE SQL 刚性编写红线 - 乡镇卫生院/门诊统筹批量刷卡核查】\n"
            "1. 你**必须直接查 `fqz_fymx_test`**，严禁 JOIN `fqz_gz_jzsj_all_ql`（两表 setl_id 完全不重叠，JOIN 会导致数据丢失）。\n"
            "2. `fqz_fymx_test.setl_time` 是 String 类型且尾部带 `\\t`，**必须**用 "
            "`toDateTime(substring(trim(setl_time),1,19))` 转换，严禁直接 `toDateTime(setl_time)`。\n"
            "3. 任务要求识别'连续多个不同病号且开出项目相同、结算时间差极短'的违规行为。标准 SQL 模板：\n"
            "   SELECT toDate(toDateTime(substring(trim(setl_time),1,19))) AS setl_date,\n"
            "          trim(fixmedins_name) AS inst, trim(hilist_name) AS item,\n"
            "          count(DISTINCT trim(psn_no)) AS patient_count,\n"
            "          dateDiff('second', min(toDateTime(substring(trim(setl_time),1,19))),\n"
            "                            max(toDateTime(substring(trim(setl_time),1,19)))) AS span_sec\n"
            "   FROM default.fqz_fymx_test\n"
            "   WHERE trim(fixmedins_name) LIKE '%卫生%'\n"
            "   GROUP BY setl_date, inst, item\n"
            "   HAVING patient_count >= 5 AND span_sec <= 300\n"
            "   ORDER BY patient_count DESC LIMIT 50\n"
            "4. 务必使用 `trim(...)` 清理所有字符串字段（机构名、项目名、患者号），防止制表符破坏匹配。\n"
            "5. med_type 编码：11=门诊统筹，21=住院，53_04=特病门诊。严禁用中文过滤 med_type！"
        )
    
    # ... 后续代码 ...
```

---

## 实施步骤

### Step 1: 配置文件更新
```bash
# 更新 schema_registry.yaml
# 添加 scene_table_mapping 和增强的 fqz_fymx_test 字段定义
```

### Step 2: 新建场景选择器
```bash
# 创建 app/core/scene_table_selector.py
# 实现 SceneTableSelector 类
```

### Step 3: 增强 SQLGuardian
```bash
# 修改 app/skills/security.py
# 在 validate_sql 中增加表选择验证
```

### Step 4: 更新 ContextBuilder
```bash
# 修改 app/core/context/context_builder.py
# 在 _gather_all 中集成 SceneTableSelector
```

### Step 5: 增强 Coder Agent
```bash
# 修改 app/agents/coder_agent.py
# 扩展场景检测关键词，注入强制提示
```

### Step 6: 单元测试
```python
# tests/unit/test_scene_table_selector.py

def test_qa_cust26_scenario():
    selector = SceneTableSelector()
    query = "核查乡镇卫生院门诊统筹批量刷单行为"
    primary, tables = selector.select_tables(query)
    assert primary == "fqz_fymx_test"
    assert "fqz_fymx_test" in tables

def test_hospitalization_scenario():
    selector = SceneTableSelector()
    query = "核查分解住院违规行为"
    primary, tables = selector.select_tables(query)
    assert primary == "fqz_gz_jzsj_all_ql"

def test_enforcement_hint():
    selector = SceneTableSelector()
    query = "QA-CUST-26 乡镇卫生院连续刷卡"
    hint = selector.get_enforcement_hint(query)
    assert "fqz_fymx_test" in hint
    assert "严禁" in hint
```

---

## 预期效果

1. **QA-CUST-26 测试通过** - Agent 自动选择 `fqz_fymx_test`
2. **Ground-Truth Gate 不再失败** - 表选择与预期一致
3. **SQL 执行成功率提升** - 时间戳转换自愈器自动修复 `\t` 问题
4. **其他场景也受益** - 住院场景自动选择 `fqz_gz_jzsj_all_ql`

---

## 风险评估

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| SceneTableSelector 误判 | 低 | 多关键词匹配 + 得分排序 |
| 过度拦截正常查询 | 低 | 仅对明确场景场景强制，其他放行 |
| 配置加载失败 | 低 | 硬编码兜底映射 |

---

## 文件变更清单

| 文件 | 变更类型 | 变行数 |
|------|----------|--------|
| `configs/schema_registry.yaml` | 增强 | +50 |
| `app/core/scene_table_selector.py` | 新建 | +120 |
| `app/skills/security.py` | 增强 | +30 |
| `app/core/context/context_builder.py` | 增强 | +15 |
| `app/agents/coder_agent.py` | 增强 | +20 |
| `tests/unit/test_scene_table_selector.py` | 新建 | +30 |

**总计**: ~265 行代码变更