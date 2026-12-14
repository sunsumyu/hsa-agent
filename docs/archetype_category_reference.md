# ArchetypeCategory（医保审计任务原型分类）详解

> **源码位置**：[`app/core/registry/archetype_registry.py`](../app/core/registry/archetype_registry.py)

`ArchetypeCategory` 用于将用户的自然语言审计意图路由到对应的**医保审计任务原型（`AuditArchetype`）**，进而约束后续的选表范围、SQL 结构（如是否强制 `GROUP BY`、是否禁止裸 `LIMIT`）以及规则校验逻辑。

---

## 一、11 个枚举字段逐项详解

| 枚举名 | 枚举值 | 中文名称 | 核心业务含义与典型审计场景 |
| :--- | :--- | :--- | :--- |
| `RECONCILIATION` | `"reconciliation"` | 对账核销类 | 跨表或跨口径的数量/金额一致性核对（如 HIS 收费明细 vs 医保结算清单、医嘱执行 vs 实际计费、进销存账实核对），识别多收、漏收、账实不符。 |
| `INVENTORY` | `"inventory"` | 库存与进销存类 | 围绕药品/耗材的入库、出库、盘点、结存及消耗量展开审计，识别进销存倒挂（卖出/使用量大于购入+期初库存）、虚构入库或虚假消耗。 |
| `RANKING` | `"ranking"` | 排名与 Top-N 统计类 | 按金额、频次、人数、违规率等指标进行聚合排序（如费用 Top 10 科室/医生、开药金额最高参保人），通常强制要求 `GROUP BY` + `ORDER BY`。 |
| `GENDER_CONFLICT` | `"gender_conflict"` | 性别冲突类 | 患者性别与诊疗项目、药品适应症或疾病诊断存在生理/医学逻辑矛盾（如男性患者开具妇科检查/产科项目，女性患者开具前列腺相关诊疗）。 |
| `CLINICAL_CATALOG` | `"clinical_catalog"` | 临床目录/超范围用药与诊疗类 | 对照医保目录、临床指南或限定支付范围（适应症、年龄、科室、级别限制）进行合规校验，识别超适应症用药、限用年龄/科室冲突、目录外违规报销。 |
| `MISSING_COMPANION` | `"missing_companion"` | 缺失伴随项目类 | 主诊疗/手术/检查在临床或计费规范上必须伴随特定前置或配套项目但明细缺失（如收手术费却无麻醉/术前检查费、收检验费却无采样/医嘱），常用于识别虚构医疗服务。 |
| `TEMPORAL_OVERLAP` | `"temporal_overlap"` | 时间重叠/时序冲突类 | 同一患者、医生或设备在时间维度上存在不合常理的重叠或冲突（如挂床住院期间同时在门诊或异地刷卡、重复住院、跨院重叠就诊）。 |
| `REVERSAL_REFUND` | `"reversal_refund"` | 冲正退费类 | 针对正负账单抵消、退费、冲销记录的识别与净额核算，防止将已冲正记录误判为违规，并排查“假退费”或异常高频冲正套利。 |
| `SPLIT_BILLING` | `"split_billing"` | 分解收费/拆单计费类 | 将本应打包、按次或按疗程合并计费的项目拆分为多个小项、多次或跨日/跨科重复收费；或短时间内反复出入院（分解住院）以规避限额。 |
| `DRUG_RESALE` | `"drug_resale"` | 倒卖药品/异常取药类 | 识别参保人或机构涉嫌套取、囤积、倒卖医保药品（“回流药”）的行为，如短时间跨多家医院/药店超量开取慢病药或高值药、超临床合理日剂量（DDD）开药。 |
| `GENERAL_AUDIT` | `"general_audit"` | 通用审计（兜底类别） | 无法归入上述 10 个特定原型的通用查询或复合型审计需求；同时作为 YAML 配置解析失败或未指定 `category` 时的默认回退值。 |

---

## 二、带详细注释的枚举定义

```python
class ArchetypeCategory(str, Enum):
    """医保审计任务原型分类枚举 (用于意图路由与 SQL/规则约束)"""

    RECONCILIATION = "reconciliation"        # 对账核销：跨表/跨口径数量与金额一致性核对（如收费明细 vs 结算清单、账实核对）
    INVENTORY = "inventory"                  # 库存进销存：药品/耗材的入库、出库、盘点结存及进销存倒挂核查
    RANKING = "ranking"                      # 排名统计：按金额、频次等指标聚合排序的 Top-N 分析（通常强依赖 GROUP BY + ORDER BY）
    GENDER_CONFLICT = "gender_conflict"      # 性别冲突：患者性别与诊疗项目/药品/诊断不匹配（如男性开具妇科项目）
    CLINICAL_CATALOG = "clinical_catalog"    # 临床目录：超医保目录、超适应症、超限定支付范围（年龄/科室/级别）等合规校验
    MISSING_COMPANION = "missing_companion"  # 缺失伴随项：主项目存在但缺少必配的前置/伴随项目（如收手术费却无麻醉/检验记录）
    TEMPORAL_OVERLAP = "temporal_overlap"    # 时间重叠：同一主体在时间轴上的冲突（如住院期间门诊刷卡、挂床/重叠住院）
    REVERSAL_REFUND = "reversal_refund"      # 冲正退费：正负抵消记录识别、净额核算及异常退费/冲正行为排查
    SPLIT_BILLING = "split_billing"          # 分解收费：将打包/按次项目拆项计费，或短周期分解住院以规避限额
    DRUG_RESALE = "drug_resale"              # 倒卖药品：跨机构超量开药、超合理用量囤药等疑似“回流药”套保行为
    GENERAL_AUDIT = "general_audit"          # 通用审计：无法归入上述特定原型的复合/通用审计需求（同时作为默认兜底值）
```
