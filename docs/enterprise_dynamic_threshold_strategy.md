# 企业级动态阈值策略规范文档

> [!NOTE]
> **历史设计规格与现行边界说明**：核心意图解析与决策引擎已落地于 `app/core/threshold/`（`threshold_intent_parser.py`、`business_context_detector.py`、`threshold_decision_engine.py`、`threshold_config_provider.py`），但文档中规划的 `BaselineCalculator`（`baseline_calculator.py`）未独立建文件，且部分旧引用路径现已迁至 `domains/hsa/`（`domains/hsa/infra/db_conn.py`、`domains/hsa/context/funnel.py`、`domains/hsa/agents/coder_agent.py`、`domains/hsa/configs/prompts/*.yaml`）；现行测试见 `tests/unit/test_threshold_integration.py` 与 `tests/unit/threshold/test_threshold_config_provider_red.py`。

# ============================================================
# Enterprise Dynamic Threshold Strategy
# ============================================================
# 企业级动态阈值策略规范文档
# 解决问题：固定阈值不适配不同业务场景（药店/门诊/住院）
# 解决问题：用户自然语言"大额/异常"无法精确映射阈值
# 解决问题：Phase1基线计算未自动化执行
# ============================================================

## 一、架构设计概览

### 1.1 核心组件

```
用户自然语言查询
       │
       ▼
┌─────────────────────────────────────────────┐
│  Threshold Intent Parser (阈值意图解析器)    │
│  - 解析异常程度关键词                        │
│  - 解析具体数值阈值                          │
│  - 解析统计方法偏好                          │
└─────────────────────────────────────────────┘
       │
       ▼
┌─────────────────────────────────────────────┐
│  Business Context Detector (业务场景探测器)  │
│  - 自动识别 med_type (药店/门诊/住院)        │
│  - 推断业务场景类型                          │
│  - 选择对应的阈值矩阵                        │
└─────────────────────────────────────────────┘
       │
       ▼
┌─────────────────────────────────────────────┐
│  Threshold Decision Engine (阈值决策引擎)    │
│  - 多维度阈值矩阵匹配                        │
│  - 配置文件驱动                              │
│  - 决策日志与可观测性                        │
└─────────────────────────────────────────────┘
       │
       ▼
┌─────────────────────────────────────────────┐
│  Baseline Calculator (基线计算服务)          │
│  - 自动执行 Phase 1 分位数查询               │
│  - 支持多分位数 (P90/P95/P99)               │
│  - 支持多维度聚合 (全局/机构/科室)           │
└─────────────────────────────────────────────┘
       │
       ▼
   SQL执行与报告生成
```

### 1.2 数据流

```python
# 用户查询
query = "查最近5年单次结算金额排名最高的异常案件"

# 1. 阈值意图解析
intent = ThresholdIntentParser.parse(query)
# 输出: {
#     "anomaly_degree": "HIGH",  # 高异常程度
#     "user_threshold": None,    # 用户未指定具体数值
#     "statistical_preference": "RANKING",  # 排名类查询
# }

# 2. 业务场景探测
context = BusinessContextDetector.detect(query, table_metadata)
# 输出: {
#     "business_type": "PHARMACY",  # 药店购药场景
#     "med_type": "定点药店购药",
#     "time_granularity": "SINGLE_SETL",  # 单次结算
# }

# 3. 阈值决策
decision = ThresholdDecisionEngine.decide(intent, context)
# 输出: {
#     "strategy": "DYNAMIC_QUANTILE_P95",
#     "hard_threshold": None,  # 药店场景不使用固定阈值
#     "baseline_sql": "SELECT quantile(0.95)(medfee_sumamt) FROM fqz_gz_jzsj_all_ql",
#     "reason": "药店购药金额分布较低，使用动态分位数更合理",
# }

# 4. 基线计算（自动执行）
baseline = BaselineCalculator.execute(decision["baseline_sql"])
# 输出: {"baseline_value": 328.5, "quantile": 0.95, "sample_count": 2138354}

# 5. SQL生成（使用计算出的基线值）
sql = f"SELECT ... WHERE medfee_sumamt >= {baseline['baseline_value']}"
```

## 二、配置文件设计

### 2.1 阈值矩阵配置 (configs/threshold_matrix.yaml)

```yaml
# ============================================================
# 阈值矩阵配置 - 企业级动态阈值策略核心配置
# ============================================================

# ── 业务场景定义 (Business Scenarios) ───────────────────────
business_scenarios:
  PHARMACY:
    name: "药店购药"
    med_type_patterns: ["定点药店购药", "药店", "购药"]
    description: "定点零售药店购药场景，金额通常较低"
    threshold_strategy: "DYNAMIC_QUANTILE"  # 强制使用动态分位数
    hard_threshold_recommended: false       # 不推荐固定阈值

  OUTPATIENT:
    name: "门诊就医"
    med_type_patterns: ["门诊统筹", "门诊", "11", "普通门诊"]
    description: "门诊就医场景，金额中等"
    threshold_strategy: "DYNAMIC_QUANTILE_OR_HARD"
    hard_threshold_recommended: true
    default_hard_threshold: 5000

  INPATIENT:
    name: "住院就医"
    med_type_patterns: ["住院", "21", "普通住院"]
    description: "住院就医场景，金额较高"
    threshold_strategy: "HARD_THRESHOLD_OR_DYNAMIC"
    hard_threshold_recommended: true
    default_hard_threshold: 10000

  SPECIAL_DISEASE:
    name: "特病门诊"
    med_type_patterns: ["特病门诊", "53_04", "慢性病"]
    description: "特殊病种门诊，长期治疗"
    threshold_strategy: "DYNAMIC_QUANTILE"
    hard_threshold_recommended: false

# ── 异常程度映射 (Anomaly Degree Mapping) ────────────────────
anomaly_degree_mapping:
  # 用户语言中的关键词 → 异常程度等级 → 分位数策略
  keywords_to_degree:
    HIGH:
      keywords: ["排名最高", "最大", "极端", "异常大", "巨额"]
      quantile: 0.99
      multiplier: 1.5  # 高异常程度时，阈值放大1.5倍
      
    MEDIUM:
      keywords: ["大额", "高额", "异常", "偏高", "超出正常"]
      quantile: 0.95
      multiplier: 1.0
      
    LOW:
      keywords: ["偏高", "较高", "偏高", "略高"]
      quantile: 0.90
      multiplier: 0.8
      
    USER_SPECIFIED:
      keywords: []  # 无关键词，通过数值提取识别
      quantile: null  # 使用用户指定的值
      multiplier: 1.0

# ── 统计方法偏好映射 (Statistical Preference) ────────────────
statistical_preference_mapping:
  RANKING:
    keywords: ["排名", "排前", "前几", "列出"]
    description: "排名类查询，直接按金额排序，不强制阈值"
    threshold_optional: true
    
  COUNT_BASED:
    keywords: ["多少", "几个", "数量", "频次"]
    description: "计数类查询，需要阈值来定义异常"
    threshold_optional: false
    
  AGGREGATION:
    keywords: ["汇总", "总计", "累计", "总额"]
    description: "聚合类查询，按分组统计"
    threshold_optional: false
    
  COMPARISON:
    keywords: ["高于", "超过", "大于", "比...高"]
    description: "比较类查询，用户可能指定阈值"
    threshold_optional: false

# ── 分位数策略配置 (Quantile Strategy) ────────────────────────
quantile_strategies:
  # 不同业务场景的分位数推荐值
  by_business_scenario:
    PHARMACY:
      default: 0.95
      alternatives: [0.90, 0.99]
      reason: "药店金额分布偏左，P95即可捕获异常"
      
    OUTPATIENT:
      default: 0.95
      alternatives: [0.90, 0.99]
      
    INPATIENT:
      default: 0.90
      alternatives: [0.95, 0.99]
      reason: "住院金额分布较宽，P90已足够"
      
  # 不同时间粒度的分位数推荐值
  by_time_granularity:
    SINGLE_SETL:    # 单次结算
      default: 0.95
      
    MONTHLY:        # 月度汇总
      default: 0.90
      
    YEARLY:         # 年度汇总
      default: 0.85

# ── 阈值安全边界 (Threshold Safety Bounds) ───────────────────
safety_bounds:
  # 防止分位数计算得到过低或过高的阈值
  min_threshold_by_scenario:
    PHARMACY: 100       # 药店最低阈值100元
    OUTPATIENT: 500     # 门诊最低阈值500元
    INPATIENT: 5000     # 住院最低阈值5000元
    
  max_threshold_by_scenario:
    PHARMACY: 50000     # 药店最高阈值5万元
    OUTPATIENT: 100000  # 门诊最高阈值10万元
    INPATIENT: 500000   # 住院最高阈值50万元

# ── 降级策略 (Fallback Strategy) ────────────────────────────
fallback:
  # Phase 1 基线计算失败时的降级策略
  baseline_calculation_failure:
    strategy: "USE_CONFIG_DEFAULT"
    defaults:
      PHARMACY: 500
      OUTPATIENT: 3000
      INPATIENT: 15000
      
  # 无数据时的降级策略
  empty_data:
    strategy: "RETURN_ZERO_FINDINGS"
    report_template: "物理穿透审计已完成，扫描了N条记录，未发现异常数据"

# ── 可观测性配置 (Observability) ────────────────────────────
observability:
  enable_decision_logging: true
  log_threshold_decisions: true
  log_baseline_calculations: true
  metrics_prefix: "hsa.threshold"
```

## 三、核心实现代码

### 3.1 阈值意图解析器 (threshold_intent_parser.py)

```python
"""
阈值意图解析器 - 从用户自然语言解析阈值意图
"""
import re
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from loguru import logger

@dataclass
class ThresholdIntent:
    """阈值意图数据结构"""
    anomaly_degree: str  # HIGH/MEDIUM/LOW/USER_SPECIFIED
    user_threshold: Optional[float]  # 用户指定的数值阈值
    statistical_preference: str  # RANKING/COUNT_BASED/AGGREGATION/COMPARISON
    confidence: float  # 解析置信度
    raw_keywords: List[str]  # 匹配到的原始关键词

class ThresholdIntentParser:
    """从用户自然语言解析阈值相关意图"""
    
    # 数值提取正则
    NUMBER_PATTERN = re.compile(
        r'(?:超过|高于|大于|>=|≥|不少于|至少|大于等于)\s*'
        r'(?:¥|元)?\s*'
        r'(\d+(?:\.\d+)?(?:万|千|百)?(?:元)?)',
        re.IGNORECASE
    )
    
    # 中文数字转换
    CN_NUMBER_MAP = {
        '万': 10000, '千': 1000, '百': 100,
        '十': 10, '元': 1, '块': 1
    }
    
    @classmethod
    def parse(cls, query: str, config: Dict[str, Any]) -> ThresholdIntent:
        """解析用户查询中的阈值意图"""
        
        # 1. 尝试提取用户指定的数值阈值
        user_threshold = cls._extract_user_threshold(query)
        
        # 2. 识别异常程度关键词
        anomaly_degree, matched_keywords = cls._detect_anomaly_degree(
            query, config.get("anomaly_degree_mapping", {})
        )
        
        # 3. 识别统计方法偏好
        statistical_preference = cls._detect_statistical_preference(
            query, config.get("statistical_preference_mapping", {})
        )
        
        # 4. 如果用户指定了阈值，强制使用 USER_SPECIFIED
        if user_threshold is not None:
            anomaly_degree = "USER_SPECIFIED"
        
        # 5. 计算置信度
        confidence = cls._calculate_confidence(
            user_threshold, matched_keywords, statistical_preference
        )
        
        return ThresholdIntent(
            anomaly_degree=anomaly_degree,
            user_threshold=user_threshold,
            statistical_preference=statistical_preference,
            confidence=confidence,
            raw_keywords=matched_keywords
        )
    
    @classmethod
    def _extract_user_threshold(cls, query: str) -> Optional[float]:
        """提取用户指定的数值阈值"""
        match = cls.NUMBER_PATTERN.search(query)
        if not match:
            return None
            
        num_str = match.group(1)
        
        # 解析中文数字单位
        value = 0.0
        current = ""
        
        for char in num_str:
            if char.isdigit() or char == '.':
                current += char
            elif char in cls.CN_NUMBER_MAP:
                if current:
                    value += float(current) * cls.CN_NUMBER_MAP[char]
                    current = ""
                else:
                    value += cls.CN_NUMBER_MAP[char]
        
        if current:
            value += float(current)
        
        logger.info(f"📊 [ThresholdIntent] 提取用户阈值: '{num_str}' -> {value}")
        return value
    
    @classmethod
    def _detect_anomaly_degree(
        cls, 
        query: str, 
        config: Dict[str, Any]
    ) -> tuple[str, List[str]]:
        """识别异常程度关键词"""
        matched_keywords = []
        
        for degree, mapping in config.get("keywords_to_degree", {}).items():
            for kw in mapping.get("keywords", []):
                if kw in query.lower():
                    matched_keywords.append(kw)
                    return degree, matched_keywords
        
        # 默认中等异常程度
        return "MEDIUM", matched_keywords
    
    @classmethod
    def _detect_statistical_preference(
        cls,
        query: str,
        config: Dict[str, Any]
    ) -> str:
        """识别统计方法偏好"""
        for preference, mapping in config.items():
            for kw in mapping.get("keywords", []):
                if kw in query.lower():
                    return preference
        
        return "COUNT_BASED"  # 默认
    
    @classmethod
    def _calculate_confidence(
        cls,
        user_threshold: Optional[float],
        matched_keywords: List[str],
        preference: str
    ) -> float:
        """计算解析置信度"""
        # 用户指定数值 -> 高置信度
        if user_threshold is not None:
            return 0.95
        
        # 匹配到关键词 -> 中等置信度
        if matched_keywords:
            return 0.7 + 0.1 * len(matched_keywords)
        
        # 无明确指示 -> 低置信度
        return 0.5
```

### 3.2 业务场景探测器 (business_context_detector.py)

```python
"""
业务场景探测器 - 自动识别医疗业务场景类型
"""
from typing import Dict, Any, Optional
from dataclasses import dataclass
from loguru import logger

@dataclass
class BusinessContext:
    """业务场景上下文"""
    business_type: str  # PHARMACY/OUTPATIENT/INPATIENT/SPECIAL_DISEASE
    med_type: Optional[str]  # 原始 med_type 字段值
    time_granularity: str  # SINGLE_SETL/MONTHLY/YEARLY
    table_name: str  # 主表名
    confidence: float

class BusinessContextDetector:
    """自动识别医疗业务场景"""
    
    @classmethod
    def detect(
        cls,
        query: str,
        table_metadata: Dict[str, Any],
        config: Dict[str, Any]
    ) -> BusinessContext:
        """探测业务场景"""
        
        # 1. 从查询文本推断
        query_based_type = cls._detect_from_query(query, config)
        
        # 2. 从表元数据推断（更精确）
        metadata_based_type = cls._detect_from_metadata(table_metadata, config)
        
        # 3. 合并决策（元数据优先）
        final_type = metadata_based_type or query_based_type or "PHARMACY"
        
        # 4. 推断时间粒度
        time_granularity = cls._detect_time_granularity(query)
        
        # 5. 获取置信度
        confidence = 0.9 if metadata_based_type else 0.7 if query_based_type else 0.5
        
        logger.info(
            f"🔍 [BusinessContext] 业务场景探测: "
            f"query={query_based_type}, metadata={metadata_based_type}, "
            f"final={final_type}, granularity={time_granularity}"
        )
        
        return BusinessContext(
            business_type=final_type,
            med_type=table_metadata.get("med_type"),
            time_granularity=time_granularity,
            table_name=table_metadata.get("table_name", "fqz_gz_jzsj_all_ql"),
            confidence=confidence
        )
    
    @classmethod
    def _detect_from_query(cls, query: str, config: Dict[str, Any]) -> Optional[str]:
        """从查询文本推断业务场景"""
        scenarios = config.get("business_scenarios", {})
        
        for scenario_id, scenario in scenarios.items():
            for pattern in scenario.get("med_type_patterns", []):
                if pattern.lower() in query.lower():
                    return scenario_id
        
        return None
    
    @classmethod
    def _detect_from_metadata(
        cls, 
        table_metadata: Dict[str, Any],
        config: Dict[str, Any]
    ) -> Optional[str]:
        """从表元数据推断业务场景"""
        med_type = table_metadata.get("med_type", "")
        scenarios = config.get("business_scenarios", {})
        
        for scenario_id, scenario in scenarios.items():
            for pattern in scenario.get("med_type_patterns", []):
                if pattern.lower() in str(med_type).lower():
                    return scenario_id
        
        return None
    
    @classmethod
    def _detect_time_granularity(cls, query: str) -> str:
        """推断时间粒度"""
        if "单次" in query or "单笔" in query or "每次" in query:
            return "SINGLE_SETL"
        elif "月" in query or "月度" in query:
            return "MONTHLY"
        elif "年" in query or "年度" in query:
            return "YEARLY"
        else:
            return "SINGLE_SETL"  # 默认单次
```

### 3.3 阈值决策引擎 (threshold_decision_engine.py)

```python
"""
阈值决策引擎 - 企业级动态阈值策略核心
"""
import yaml
import os
from typing import Dict, Any, Optional
from dataclasses import dataclass
from loguru import logger

from .threshold_intent_parser import ThresholdIntent, ThresholdIntentParser
from .business_context_detector import BusinessContext, BusinessContextDetector

@dataclass
class ThresholdDecision:
    """阈值决策结果"""
    strategy: str  # HARD_THRESHOLD / DYNAMIC_QUANTILE_P90/P95/P99
    hard_threshold: Optional[float]  # 固定阈值值
    quantile: Optional[float]  # 分位数
    baseline_sql: Optional[str]  # Phase 1 基线 SQL
    reason: str  # 决策理由
    safety_bounds: Dict[str, float]  # 安全边界
    confidence: float

class ThresholdDecisionEngine:
    """企业级阈值决策引擎"""
    
    _config: Dict[str, Any] = None
    
    @classmethod
    def _load_config(cls) -> Dict[str, Any]:
        """加载配置"""
        if cls._config is None:
            config_path = "configs/threshold_matrix.yaml"
            if os.path.exists(config_path):
                with open(config_path, "r", encoding="utf-8") as f:
                    cls._config = yaml.safe_load(f)
            else:
                logger.warning("⚠️ [ThresholdEngine] 配置文件不存在，使用默认配置")
                cls._config = cls._default_config()
        return cls._config
    
    @classmethod
    def _default_config(cls) -> Dict[str, Any]:
        """默认配置"""
        return {
            "business_scenarios": {
                "PHARMACY": {
                    "threshold_strategy": "DYNAMIC_QUANTILE",
                    "hard_threshold_recommended": False
                },
                "OUTPATIENT": {
                    "threshold_strategy": "DYNAMIC_QUANTILE_OR_HARD",
                    "default_hard_threshold": 5000
                },
                "INPATIENT": {
                    "threshold_strategy": "HARD_THRESHOLD_OR_DYNAMIC",
                    "default_hard_threshold": 10000
                }
            },
            "anomaly_degree_mapping": {
                "keywords_to_degree": {
                    "HIGH": {"quantile": 0.99, "keywords": ["排名最高", "最大", "极端"]},
                    "MEDIUM": {"quantile": 0.95, "keywords": ["大额", "异常"]},
                    "LOW": {"quantile": 0.90, "keywords": ["偏高"]}
                }
            },
            "safety_bounds": {
                "min_threshold_by_scenario": {"PHARMACY": 100, "OUTPATIENT": 500, "INPATIENT": 5000},
                "max_threshold_by_scenario": {"PHARMACY": 50000, "OUTPATIENT": 100000, "INPATIENT": 500000}
            },
            "fallback": {
                "baseline_calculation_failure": {
                    "defaults": {"PHARMACY": 500, "OUTPATIENT": 3000, "INPATIENT": 15000}
                }
            }
        }
    
    @classmethod
    def decide(
        cls,
        intent: ThresholdIntent,
        context: BusinessContext,
        table_metadata: Optional[Dict[str, Any]] = None
    ) -> ThresholdDecision:
        """做出阈值决策"""
        
        config = cls._load_config()
        
        # 1. 用户指定阈值 -> 直接使用
        if intent.anomaly_degree == "USER_SPECIFIED" and intent.user_threshold:
            return cls._create_user_threshold_decision(
                intent.user_threshold, 
                context, 
                config
            )
        
        # 2. 排名类查询 -> 不强制阈值
        if intent.statistical_preference == "RANKING":
            return cls._create_ranking_decision(context, config)
        
        # 3. 根据业务场景 + 异常程度决策
        return cls._create_dynamic_decision(intent, context, config, table_metadata)
    
    @classmethod
    def _create_user_threshold_decision(
        cls,
        threshold: float,
        context: BusinessContext,
        config: Dict[str, Any]
    ) -> ThresholdDecision:
        """创建用户指定阈值决策"""
        
        # 应用安全边界
        bounds = config.get("safety_bounds", {})
        min_bounds = bounds.get("min_threshold_by_scenario", {})
        max_bounds = bounds.get("max_threshold_by_scenario", {})
        
        min_t = min_bounds.get(context.business_type, 0)
        max_t = max_bounds.get(context.business_type, float("inf"))
        
        final_threshold = max(min_t, min(max_t, threshold))
        
        return ThresholdDecision(
            strategy="HARD_THRESHOLD_USER_SPECIFIED",
            hard_threshold=final_threshold,
            quantile=None,
            baseline_sql=None,
            reason=f"用户明确指定阈值 {threshold}元，应用安全边界后为 {final_threshold}元",
            safety_bounds={"min": min_t, "max": max_t},
            confidence=0.95
        )
    
    @classmethod
    def _create_ranking_decision(
        cls,
        context: BusinessContext,
        config: Dict[str, Any]
    ) -> ThresholdDecision:
        """创建排名类查询决策 - 不强制阈值，直接排序"""
        
        return ThresholdDecision(
            strategy="RANKING_NO_THRESHOLD",
            hard_threshold=None,
            quantile=None,
            baseline_sql=None,
            reason="排名类查询，按金额排序即可，不强制阈值过滤",
            safety_bounds={},
            confidence=0.9
        )
    
    @classmethod
    def _create_dynamic_decision(
        cls,
        intent: ThresholdIntent,
        context: BusinessContext,
        config: Dict[str, Any],
        table_metadata: Optional[Dict[str, Any]]
    ) -> ThresholdDecision:
        """创建动态阈值决策"""
        
        scenarios = config.get("business_scenarios", {})
        degree_mapping = config.get("anomaly_degree_mapping", {}).get("keywords_to_degree", {})
        quantile_config = config.get("quantile_strategies", {})
        
        # 1. 获取业务场景配置
        scenario_config = scenarios.get(context.business_type, {})
        scenario_strategy = scenario_config.get("threshold_strategy", "DYNAMIC_QUANTILE")
        
        # 2. 获取异常程度对应的分位数
        degree_config = degree_mapping.get(intent.anomaly_degree, {})
        base_quantile = degree_config.get("quantile", 0.95)
        
        # 3. 业务场景可能覆盖分位数
        scenario_quantile_config = quantile_config.get("by_business_scenario", {}).get(context.business_type, {})
        final_quantile = scenario_quantile_config.get("default", base_quantile)
        
        # 4. 时间粒度可能调整分位数
        granularity_config = quantile_config.get("by_time_granularity", {}).get(context.time_granularity, {})
        if granularity_config:
            final_quantile = granularity_config.get("default", final_quantile)
        
        # 5. 决策策略
        if scenario_strategy == "DYNAMIC_QUANTILE":
            # 强制使用动态分位数
            strategy = f"DYNAMIC_QUANTILE_P{int(final_quantile * 100)}"
            hard_threshold = None
            
        elif scenario_strategy == "HARD_THRESHOLD_OR_DYNAMIC":
            # 优先固定阈值，但可动态
            hard_threshold = scenario_config.get("default_hard_threshold", 10000)
            strategy = "HARD_THRESHOLD"
            # 但仍生成 baseline_sql 以备降级
            
        else:
            # 混合策略
            strategy = f"DYNAMIC_QUANTILE_P{int(final_quantile * 100)}"
            hard_threshold = scenario_config.get("default_hard_threshold")
        
        # 6. 生成 Phase 1 基线 SQL
        baseline_sql = cls._build_baseline_sql(
            final_quantile, 
            context, 
            table_metadata
        )
        
        # 7. 安全边界
        bounds = config.get("safety_bounds", {})
        safety_bounds = {
            "min": bounds.get("min_threshold_by_scenario", {}).get(context.business_type, 0),
            "max": bounds.get("max_threshold_by_scenario", {}).get(context.business_type, float("inf"))
        }
        
        # 8. 构建决策理由
        reason = cls._build_decision_reason(
            strategy, final_quantile, hard_threshold, 
            context, intent, scenario_config
        )
        
        # 9. 记录决策日志
        logger.info(
            f"🧠 [ThresholdDecision] 阈值决策完成: "
            f"strategy={strategy}, quantile={final_quantile}, "
            f"hard_threshold={hard_threshold}, business_type={context.business_type}"
        )
        
        return ThresholdDecision(
            strategy=strategy,
            hard_threshold=hard_threshold,
            quantile=final_quantile,
            baseline_sql=baseline_sql,
            reason=reason,
            safety_bounds=safety_bounds,
            confidence=context.confidence * intent.confidence
        )
    
    @classmethod
    def _build_baseline_sql(
        cls,
        quantile: float,
        context: BusinessContext,
        table_metadata: Optional[Dict[str, Any]]
    ) -> str:
        """构建 Phase 1 基线 SQL"""
        
        metric = "medfee_sumamt"  # 默认金额字段
        table = context.table_name
        
        sql = f"SELECT quantile({quantile})({metric}) AS baseline FROM {table}"
        
        return sql
    
    @classmethod
    def _build_decision_reason(
        cls,
        strategy: str,
        quantile: float,
        hard_threshold: Optional[float],
        context: BusinessContext,
        intent: ThresholdIntent,
        scenario_config: Dict[str, Any]
    ) -> str:
        """构建决策理由"""
        
        parts = [
            f"业务场景: {context.business_type} ({scenario_config.get('name', '未知')})",
            f"异常程度: {intent.anomaly_degree}",
            f"时间粒度: {context.time_granularity}",
            f"决策策略: {strategy}",
        ]
        
        if hard_threshold:
            parts.append(f"固定阈值: {hard_threshold}元")
        
        if quantile:
            parts.append(f"分位数: P{int(quantile * 100)}")
        
        parts.append(f"置信度: {context.confidence * intent.confidence:.2f}")
        
        return " | ".join(parts)
```

### 3.4 基线计算服务 (baseline_calculator.py)

```python
"""
基线计算服务 - 自动执行 Phase 1 分位数查询
"""
from typing import Dict, Any, Optional
from dataclasses import dataclass
from loguru import logger

from app.infra.db_conn import get_clickhouse_client

@dataclass
class BaselineResult:
    """基线计算结果"""
    baseline_value: float
    quantile: float
    sample_count: int
    time_range: Optional[tuple]
    success: bool
    error_message: Optional[str]

class BaselineCalculator:
    """自动执行 Phase 1 基线计算"""
    
    @classmethod
    def execute(
        cls,
        baseline_sql: str,
        safety_bounds: Dict[str, float],
        fallback_default: float
    ) -> BaselineResult:
        """执行基线计算"""
        
        logger.info(f"📊 [BaselineCalculator] 执行 Phase 1 基线查询: {baseline_sql}")
        
        try:
            client = get_clickhouse_client()
            
            # 执行查询
            if hasattr(client.client, 'execute'):
                result = client.client.execute(baseline_sql)
            else:
                result = client.client.query(baseline_sql).result_rows
            
            if not result or not result[0]:
                raise ValueError("查询返回空结果")
            
            baseline_value = float(result[0][0]) if result[0][0] else 0.0
            
            # 应用安全边界
            min_t = safety_bounds.get("min", 0)
            max_t = safety_bounds.get("max", float("inf"))
            baseline_value = max(min_t, min(max_t, baseline_value))
            
            # 获取样本数量
            count_sql = f"SELECT count(*) FROM {baseline_sql.split('FROM')[1].split('WHERE')[0].strip()}"
            if hasattr(client.client, 'execute'):
                count_result = client.client.execute(count_sql)
            else:
                count_result = client.client.query(count_sql).result_rows
            
            sample_count = int(count_result[0][0]) if count_result and count_result[0] else 0
            
            logger.success(
                f"✅ [BaselineCalculator] 基线计算成功: "
                f"baseline={baseline_value}, samples={sample_count}"
            )
            
            return BaselineResult(
                baseline_value=baseline_value,
                quantile=float(baseline_sql.split("quantile(")[1].split(")")[0]),
                sample_count=sample_count,
                time_range=None,
                success=True,
                error_message=None
            )
            
        except Exception as e:
            logger.error(f"❌ [BaselineCalculator] 基线计算失败: {e}")
            
            # 降级策略：使用配置默认值
            logger.warning(f"⚠️ [BaselineCalculator] 降级使用默认阈值: {fallback_default}")
            
            return BaselineResult(
                baseline_value=fallback_default,
                quantile=0.95,  # 默认
                sample_count=0,
                time_range=None,
                success=False,
                error_message=str(e)
            )
```

## 四、集成方案

### 4.1 修改 Funnel (funnel.py)

在 `rewrite_intent()` 中集成阈值意图解析：

```python
# 在 funnel.py 的 rewrite_intent() 方法中添加

async def rewrite_intent(self, query: str, config: Any = None) -> Dict[str, Any]:
    """【漏斗第一层】Query Rewrite"""
    
    # ... 现有代码 ...
    
    # 【新增】调用阈值意图解析器
    from app.core.threshold.threshold_intent_parser import ThresholdIntentParser
    threshold_config = self._load_threshold_config()
    threshold_intent = ThresholdIntentParser.parse(query, threshold_config)
    
    # 【新增】调用业务场景探测器
    from app.core.threshold.business_context_detector import BusinessContextDetector
    # 这里需要传入表元数据，但此时可能还未获取
    # 先用查询文本推断
    business_context = BusinessContextDetector.detect(
        query, 
        {"table_name": "fqz_gz_jzsj_all_ql"},  # 默认主表
        threshold_config
    )
    
    # 合并结果
    result["threshold_intent"] = {
        "anomaly_degree": threshold_intent.anomaly_degree,
        "user_threshold": threshold_intent.user_threshold,
        "statistical_preference": threshold_intent.statistical_preference,
        "confidence": threshold_intent.confidence,
        "matched_keywords": threshold_intent.raw_keywords
    }
    
    result["business_context"] = {
        "business_type": business_context.business_type,
        "time_granularity": business_context.time_granularity,
        "confidence": business_context.confidence
    }
    
    # 【修改】基于业务场景调整 statistical_strategy
    # 如果药店场景 + 大额查询，自动选择动态分位数
    if business_context.business_type == "PHARMACY":
        if threshold_intent.anomaly_degree in ["HIGH", "MEDIUM"]:
            result["statistical_strategy"] = f"DYNAMIC_QUANTILE_P{int(threshold_config.get('anomaly_degree_mapping', {}).get('keywords_to_degree', {}).get(threshold_intent.anomaly_degree, {}).get('quantile', 0.95) * 100)}"
    
    return result
```

### 4.2 修改 Coder Agent (coder_agent.py)

在 SQL 执行前自动调用阈值决策和基线计算：

```python
# 在 coder_agent.py 的 run() 方法中添加

async def run(self, state: AgentState) -> AgentState:
    """执行审计 SQL 编码"""
    
    # ... 现有代码 ...
    
    # 【新增】获取阈值决策
    if state.get("threshold_intent") and state.get("business_context"):
        from app.core.threshold.threshold_decision_engine import ThresholdDecisionEngine
        from app.core.threshold.baseline_calculator import BaselineCalculator
        
        # 1. 调用阈值决策引擎
        decision = ThresholdDecisionEngine.decide(
            state["threshold_intent"],
            state["business_context"],
            state.get("table_metadata")
        )
        
        state["threshold_decision"] = decision
        
        # 2. 如果需要动态分位数，自动执行 Phase 1
        if decision.baseline_sql and decision.strategy.startswith("DYNAMIC_QUANTILE"):
            fallback_default = self._get_fallback_threshold(state["business_context"]["business_type"])
            
            baseline_result = BaselineCalculator.execute(
                decision.baseline_sql,
                decision.safety_bounds,
                fallback_default
            )
            
            state["baseline_result"] = baseline_result
            
            # 3. 将计算出的基线值注入 SQL 生成提示
            if baseline_result.success:
                # 替换 LLM 生成的 SQL 中的阈值
                # 或者在 prompt 中明确告知 LLM 使用这个值
                state["computed_threshold"] = baseline_result.baseline_value
    
    # ... 继续现有 LLM SQL 生成流程 ...
```

### 4.3 修改 Planner Prompt (planner.yaml)

添加动态阈值策略说明：

```yaml
## 0.3 【重要】动态阈值策略 (Dynamic Threshold Strategy)

⚠️ **企业级动态阈值策略规范**：

### 1. 业务场景自动适配
- **药店购药场景**：金额分布偏低，强制使用 P95/P99 动态分位数
- **门诊就医场景**：金额中等，可使用固定阈值或动态分位数
- **住院就医场景**：金额较高，优先使用固定阈值（10,000元），可降级动态分位数

### 2. 用户意图识别
- 用户说"排名最高"、"最大"、"极端" → 高异常程度 → P99
- 用户说"大额"、"异常" → 中异常程度 → P95
- 用户说"偏高"、"较高" → 低异常程度 → P90
- 用户明确指定数值（如"超过5000元"） → 使用用户指定值

### 3. 两阶段执行模式
- **Phase 1**：自动执行分位数计算 SQL，获取基线值
- **Phase 2**：将计算出的具体数值硬编码到审计 SQL

### 4. 安全边界保护
- 药店最低阈值：100元，最高：50,000元
- 门诊最低阈值：500元，最高：100,000元
- 住院最低阈值：5,000元，最高：500,000元

**禁止事项**：
- ❌ 在药店购药场景盲目使用 10,000 元固定阈值（会导致零召回）
- ❌ 忽略用户明确指定的阈值数值
- ❌ 不执行 Phase 1 基线计算直接使用固定阈值（除非用户指定）
```

## 五、测试验证

### 5.1 单元测试

```python
# tests/test_threshold_strategy.py

import pytest
from app.core.threshold.threshold_intent_parser import ThresholdIntentParser
from app.core.threshold.business_context_detector import BusinessContextDetector
from app.core.threshold.threshold_decision_engine import ThresholdDecisionEngine

class TestThresholdIntentParser:
    
    def test_extract_user_threshold(self):
        """测试用户阈值提取"""
        query = "查找金额超过5000元的异常结算"
        config = {}
        
        intent = ThresholdIntentParser.parse(query, config)
        
        assert intent.user_threshold == 5000.0
        assert intent.anomaly_degree == "USER_SPECIFIED"
        
    def test_detect_high_anomaly_degree(self):
        """测试高异常程度识别"""
        query = "查最近5年单次结算金额排名最高的异常案件"
        config = {
            "anomaly_degree_mapping": {
                "keywords_to_degree": {
                    "HIGH": {"keywords": ["排名最高", "最大", "极端"]}
                }
            }
        }
        
        intent = ThresholdIntentParser.parse(query, config)
        
        assert intent.anomaly_degree == "HIGH"
        assert "排名最高" in intent.raw_keywords
        
    def test_detect_ranking_preference(self):
        """测试排名偏好识别"""
        query = "查出金额排名前10的异常案件"
        config = {
            "statistical_preference_mapping": {
                "RANKING": {"keywords": ["排名", "排前"]}
            }
        }
        
        intent = ThresholdIntentParser.parse(query, config)
        
        assert intent.statistical_preference == "RANKING"


class TestBusinessContextDetector:
    
    def test_detect_pharmacy_from_metadata(self):
        """测试从元数据识别药店场景"""
        query = "查大额结算"
        table_metadata = {"med_type": "定点药店购药"}
        config = {
            "business_scenarios": {
                "PHARMACY": {"med_type_patterns": ["定点药店购药", "药店"]}
            }
        }
        
        context = BusinessContextDetector.detect(query, table_metadata, config)
        
        assert context.business_type == "PHARMACY"
        assert context.confidence == 0.9
        
    def test_detect_inpatient_from_query(self):
        """测试从查询识别住院场景"""
        query = "查住院大额结算"
        table_metadata = {}
        config = {
            "business_scenarios": {
                "INPATIENT": {"med_type_patterns": ["住院"]}
            }
        }
        
        context = BusinessContextDetector.detect(query, table_metadata, config)
        
        assert context.business_type == "INPATIENT"


class TestThresholdDecisionEngine:
    
    def test_pharmacy_dynamic_quantile_decision(self):
        """测试药店场景动态分位数决策"""
        intent = ThresholdIntent(
            anomaly_degree="HIGH",
            user_threshold=None,
            statistical_preference="COUNT_BASED",
            confidence=0.8,
            raw_keywords=["排名最高"]
        )
        
        context = BusinessContext(
            business_type="PHARMACY",
            med_type="定点药店购药",
            time_granularity="SINGLE_SETL",
            table_name="fqz_gz_jzsj_all_ql",
            confidence=0.9
        )
        
        decision = ThresholdDecisionEngine.decide(intent, context)
        
        # 药店场景应该使用动态分位数，不应该有固定阈值
        assert decision.strategy.startswith("DYNAMIC_QUANTILE")
        assert decision.hard_threshold is None
        assert decision.quantile is not None
        assert decision.baseline_sql is not None
        
    def test_user_threshold_override(self):
        """测试用户指定阈值覆盖"""
        intent = ThresholdIntent(
            anomaly_degree="USER_SPECIFIED",
            user_threshold=3000.0,
            statistical_preference="COUNT_BASED",
            confidence=0.95,
            raw_keywords=[]
        )
        
        context = BusinessContext(
            business_type="PHARMACY",
            med_type="定点药店购药",
            time_granularity="SINGLE_SETL",
            table_name="fqz_gz_jzsj_all_ql",
            confidence=0.9
        )
        
        decision = ThresholdDecisionEngine.decide(intent, context)
        
        assert decision.strategy == "HARD_THRESHOLD_USER_SPECIFIED"
        assert decision.hard_threshold == 3000.0
        
    def test_ranking_no_threshold(self):
        """测试排名类查询不强制阈值"""
        intent = ThresholdIntent(
            anomaly_degree="HIGH",
            user_threshold=None,
            statistical_preference="RANKING",
            confidence=0.8,
            raw_keywords=["排名"]
        )
        
        context = BusinessContext(
            business_type="PHARMACY",
            med_type="定点药店购药",
            time_granularity="SINGLE_SETL",
            table_name="fqz_gz_jzsj_all_ql",
            confidence=0.9
        )
        
        decision = ThresholdDecisionEngine.decide(intent, context)
        
        assert decision.strategy == "RANKING_NO_THRESHOLD"
        assert decision.hard_threshold is None
```

## 六、实施路线图

### Phase 1: 基础组件开发（1-2天）
1. 创建 `app/core/threshold/` 目录结构
2. 实现 `threshold_intent_parser.py`
3. 实现 `business_context_detector.py`
4. 创建 `configs/threshold_matrix.yaml`

### Phase 2: 决策引擎开发（2-3天）
1. 实现 `threshold_decision_engine.py`
2. 实现 `baseline_calculator.py`
3. 编写单元测试

### Phase 3: 集成到现有系统（1-2天）
1. 修改 `funnel.py` 集成阈值意图解析
2. 修改 `coder_agent.py` 集成基线自动计算
3. 修改 `planner.yaml` 和 `coder.yaml` 提示词

### Phase 4: 测试与调优（1-2天）
1. 运行现有 benchmark 测试验证
2. 调整阈值矩阵参数
3. 记录决策日志分析

## 七、预期效果

### 对 QA-CUST-27 案例

**现有问题**：
- 固定使用 10,000 元阈值
- 药店购药数据没有超过此阈值的记录
- Ground-truth 验证失败

**改进后**：
1. 识别出业务场景是 PHARMACY（药店购药）
2. 识别出用户意图是 RANKING（排名类查询）+ HIGH 异常程度
3. 决策使用 DYNAMIC_QUANTILE_P99 或 RANKING_NO_THRESHOLD
4. 自动执行 Phase 1 计算 P99 基线值（如 328.5 元）
5. 使用计算出的基线值生成 SQL
6. 成功召回排名最高的大额结算记录
7. Ground-truth 验证通过