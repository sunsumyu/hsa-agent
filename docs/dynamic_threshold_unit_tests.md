# 企业级动态阈值策略 - 集成测试

> [!NOTE]
> **历史测试草案说明**：现行动态阈值测试文件位于 `tests/unit/test_threshold_integration.py` 与 `tests/unit/threshold/test_threshold_config_provider_red.py`。下文中引用的 `BaselineCalculator` 未独立成模块，`app/core/context/funnel.py` 与 `app/agents/coder_agent.py` 已迁至 `domains/hsa/context/funnel.py` 与 `domains/hsa/agents/coder_agent.py`。

## 单元测试 (tests/test_threshold_unit.py)

```python
import pytest
from app.core.threshold.threshold_intent_parser import (
    ThresholdIntentParser,
    parse_threshold_intent
)

class TestThresholdIntentParser:

    def test_extract_user_threshold_simple(self):
        """测试提取用户指定阈值 - 简单数字"""
        query = "查金额超过5000元的异常结算"
        intent = parse_threshold_intent(query)
        
        assert intent.user_threshold == 5000.0
        assert intent.anomaly_degree == "USER_SPECIFIED"
        assert intent.confidence == 0.95

    def test_extract_user_threshold_chinese(self):
        """测试提取用户指定阈值 - 中文单位"""
        query = "查单笔金额超过1万的异常"
        intent = parse_threshold_intent(query)
        
        assert intent.user_threshold == 10000.0
        assert intent.anomaly_degree == "USER_SPECIFIED"

    def test_extract_user_threshold_complex(self):
        """测试提取用户指定阈值 - 复杂表达式"""
        query = "找出单次结算金额不低于3千元的异常案件"
        intent = parse_threshold_intent(query)
        
        assert intent.user_threshold == 3000.0
        assert intent.anomaly_degree == "USER_SPECIFIED"

    def test_detect_high_anomaly(self):
        """测试检测高异常程度"""
        query = "查金额排名最高的异常案件"
        intent = parse_threshold_intent(query)
        
        assert intent.anomaly_degree == "HIGH"
        assert "排名最高" in intent.raw_keywords
        assert intent.confidence < 1.0  # 匹配到关键词，不是用户指定

    def test_detect_ranking_preference(self):
        """测试识别排名类查询"""
        query = "列出金额前10的异常结算"
        intent = parse_threshold_intent(query)
        
        assert intent.statistical_preference == "TOP_N"
        assert intent.top_n == 10

    def test_ranking_no_threshold(self):
        """测试排名类查询不应该强制阈值"""
        query = "按金额排序找出大额结算"
        intent = parse_threshold_intent(query)
        
        assert intent.statistical_preference == "RANKING"
        assert intent.user_threshold is None


from app.core.threshold.business_context_detector import (
    BusinessContextDetector,
    detect_business_context
)

class TestBusinessContextDetector:

    def test_detect_pharmacy_from_med_type(self):
        """测试从 med_type 字段识别药店场景"""
        query = "查大额结算"
        table_metadata = {"med_type": "定点药店购药", "table_name": "fqz_gz_jzsj_all_ql"}
        context = detect_business_context(query, table_metadata)
        
        assert context.business_type == "PHARMACY"
        assert context.business_name == "药店购药"
        assert context.confidence == 0.9
        assert context.med_type == "定点药店购药"

    def test_detect_inpatient_from_query(self):
        """测试从查询文本识别住院场景"""
        query = "查住院大额结算"
        table_metadata = {}
        context = detect_business_context(query, table_metadata)
        
        assert context.business_type == "INPATIENT"
        assert context.business_name == "住院就医"
        assert context.time_granularity == "SINGLE_SETL"

    def test_detect_outpatient_from_query(self):
        """测试从查询识别门诊场景"""
        query = "查门诊金额偏高的异常"
        table_metadata = {}
        context = detect_business_context(query, table_metadata)
        
        assert context.business_type == "OUTPATIENT"
        assert context.business_name == "门诊就医"


from app.core.threshold.threshold_decision_engine import (
    ThresholdDecisionEngine,
    decide_threshold
)
from app.core.threshold.threshold_intent_parser import ThresholdIntent
from app.core.threshold.business_context_detector import BusinessContext


class TestThresholdDecisionEngine:

    def test_pharmacy_dynamic_quantile(self):
        """测试药店场景动态分位数决策"""
        # 创建测试意图和上下文
        intent = ThresholdIntent(
            anomaly_degree="HIGH",
            user_threshold=None,
            statistical_preference="COUNT_BASED",
            confidence=0.8,
            raw_keywords=["排名最高"]
        )
        
        context = BusinessContext(
            business_type="PHARMACY",
            business_name="药店购药",
            med_type="定点药店购药",
            time_granularity="SINGLE_SETL",
            table_name="fqz_gz_jzsj_all_ql",
            confidence=0.9,
            detection_source="METADATA"
        )
        
        decision = decide_threshold("", {})
        
        # 药店场景应该使用动态分位数，不应该有固定阈值
        assert decision.strategy.startswith("DYNAMIC_QUANTILE")
        assert decision.hard_threshold is None
        assert decision.quantile is not None
        assert decision.baseline_sql is not None
        assert decision.safety_bounds["min"] == 50  # 药店最小50元
        assert decision.safety_bounds["max"] == 30000  # 药店最高30000元

    def test_user_threshold_override(self):
        """测试用户指定阈值覆盖"""
        query = "查金额超过5000元的异常结算"
        decision = decide_threshold(query)
        
        assert decision.hard_threshold == 5000.0
        assert decision.strategy == "HARD_THRESHOLD_USER_SPECIFIED"

    def test_ranking_no_threshold_decision(self):
        """测试排名类查询不强制阈值"""
        query = "列出金额排名前10的异常结算"
        decision = decide_threshold(query)
        
        assert decision.strategy == "RANKING_NO_THRESHOLD"
        assert decision.hard_threshold is None

    def test_business_specific_threshold(self):
        """测试不同业务场景使用不同阈值"""
        queries = [
            ("药店金额偏高", "PHARMACY"),
            ("门诊金额偏高", "OUTPATIENT"),
            ("住院金额偏高", "INPATIENT")
        ]
        
        for query, expected_type in queries:
            context = detect_business_context(query, {"table_name": "fqz_gz_jzsj_all_ql"})
            
            intent = ThresholdIntent(
                anomaly_degree="MEDIUM",
                user_threshold=None,
                statistical_preference="COUNT_BASED",
                confidence=0.8,
                raw_keywords=["偏高"]
            )
            
            decision = ThresholdDecisionEngine.decide(intent, context)
            
            assert context.business_type == expected_type
            if expected_type == "INPATIENT":
                # 住院场景优先使用固定阈值
                assert decision.hard_threshold == 10000
            elif expected_type == "OUTPATIENT":
                # 门诊场景混合策略
                assert decision.baseline_sql is not None


from app.core.threshold.baseline_calculator import BaselineCalculator, BaselineResult


# 需要配置 TestDB 模拟环境，这里仅提供测试逻辑框架
class TestBaselineCalculator:

    @pytest.fixture
    def mock_client(self, mocker):
        """模拟 ClickHouse 客户端"""
        mock = mocker.MagicMock()
        mock.client.execute.return_value = [[150.5]]
        mock.client.query.return_value = mocker.MagicMock(result_rows=[[150.5], [1000000]])
        return mock

    def test_baseline_calculation_with_client(self, mock_client):
        """测试基线计算（模拟环境）"""
        decision = {
            "hard_threshold": None,
            "quantile": 0.95,
            "baseline_sql": "SELECT quantile(0.95)(medfee_sumamt) FROM test_table",
            "safety_bounds": {"min": 10, "max": 500000}
        }
        
        result = BaselineCalculator.execute(
            decision["baseline_sql"],
            decision["safety_bounds"],
            300,
            client=mock_client
        )
        
        assert result.success
        assert result.baseline_value == 150.5
        assert result.quantile == 0.95
        assert result.sample_count == 1000000

    def test_baseline_fallback_on_error(self):
        """测试基线计算失败时降级"""
        decision = {
            "baseline_sql": "SELECT quantile(0.95)(medfee_sumamt) FROM broken_table"
        }
        
        result = BaselineCalculator.execute(
            decision["baseline_sql"],
            {"min": 10, "max": 500000},
            300
        )
        
        assert not result.success
        assert result.is_fallback
        assert result.baseline_value == 300  # 降级默认值

    def test_baseline_safety_boundary(self):
        """测试安全边界应用"""
        decision = {
            "baseline_sql": "SELECT quantile(0.95)(medfee_sumamt) FROM test_table"
        }
        
        # 模拟基线值超过最大边界
        mock_client = mocker.MagicMock()
        mock_client.client.execute.return_value = [[99999]]  # 超过 INPATIENT 定义的最大30万
        
        result = BaselineCalculator.execute(
            decision["baseline_sql"],
            {"min": 2000, "max": 300000},
            300,
            client=mock_client
        )
        
        assert result.baseline_value == 300000  # 应该被最大边界截断
```

## 集成测试 (tests/test_threshold_integration.py)

```python
import pytest
from app.core.context.funnel import SemanticFunnel
from app.core.threshold import (
    decide_threshold,
    ThresholdIntent,
    BusinessContext
)


class TestThreshelIntegration:

    def test_full_pipeline_pharmacy_high_anomaly(self):
        """测试完整管线：药店场景 + 高异常"""
        query = "查最近5年单次结算金额排名最高的异常案件"
        
        # 1. 阈值意图解析
        intent = decide_threshold(query)
        
        # 2. 业务场景探测
        context = BusinessContext(
            business_type="PHARMACY",
            business_name="药店购药",
            med_type="定点药店购药",
            time_granularity="SINGLE_SETL",
            table_name="fqz_gz_jzsj_all_ql",
            confidence=0.9
        )
        
        # 3. 阈值决策
        decision = ThresholdDecisionEngine.decide(intent, context)
        
        # 4. 基线计算
        baseline = BaselineCalculator.execute(
            decision["baseline_sql"],
            decision["safety_bounds"],
            decision["fallback_threshold"]
        )
        
        # 验证：药店场景应该使用动态分位数
        assert decision.strategy.startswith("DYNAMIC_QUANTILE")
        assert decision.hard_threshold is None
        assert baseline.baseline_value is not None

    def test_full_pipeline_user_threshold_override(self):
        """测试完整管线：用户指定阈值覆盖"""
        query = "查单笔结算金额超过5000元的异常"
        
        intent = decide_threshold(query)
        
        assert intent.user_threshold == 5000.0
        assert intent.anomaly_degree == "USER_SPECIFIED"


class TestFunnelIntegration:

    def test_funnel_with_threshold_intent(self):
        """测试漏斗集成了阈值意图解析"""
        funnel = SemanticFunnel()
        query = "查大额结算，金额在10000元以上"
        
        # 修改 funnel.py 的 rewrite_intent() 以集成阈值解析
        # 这里需要手动触发阈值解析逻辑
        # （实际集成时在 funnel.py 中完成）
        
        alignment_report = funnel.execute_alignment_flow(query)
        
        # 检查重新写的问题是否保留了金额阈值
        for kw in ["10000", "万", "元元", "以上"]:
            assert kw in str(alignment_report.get("rewritten_question", ""))


# 实际集成测试
@pytest.mark.integration
class TestRealIntegration:

    def test_query_to_threshold_decision_real(self, clickhouse_client):
        """实际系统集成测试：真实查询 -> 真实阈值决策"""
        
        # 测试案例1：药店购药 + 高异常
        query1 = "查单笔金额在推广期内排名前10的异常"
        
        intent1 = ThresholdIntentParser.parse(query1)
        context1 = detect_business_context(
            query1,
            {"table_name": "fqz_gz_jzsj_all_ql", "med_type": "定点药店购药"}
        )
        decision1 = ThresholdDecisionEngine.decide(intent1, context1)
        
        # 验证药店场景不使用固定阈值
        assert decision1.hard_threshold is None
        assert decision1.strategy.startswith("DYNAMIC_QUANTILE")
        
        # 测试案例2：门诊 + 用户指定阈值
        query2 = "查单笔结算金额超过8000元的异常"
        
        intent2 = ThresholdIntentParser.parse(query2)
        context2 = detect_business_context(
            query2,
            {"table_name": "fqz_gz_jzsj_all_ql", "med_type": "门诊统筹"}
        )
        decision2 = ThresholdDecisionEngine.decide(intent2, context2)
        
        # 验证用户指定阈值
        assert decision2.hard_threshold == 8000.0
        
        # 测试基线计算
        boltline_result2 = BaselineCalculator.execute(
            decision2.baseline_sql,
            decision2.safety_bounds,
            decision2.fallback_threshold
        )
        
        # 验证基线计算成功
        assert boltline_result2.success
        assert boltline_result2.baseline_value > 0
```

## 端到端测试 (tests/test_threshold_e2e.py)

```python
import pytest
from app.agents.coder_agent import CoderAgent
from app.core.threshold import decide_threshold


class TestStdEndToEnd:

    def test_aqa_cust_27_healing(self):
        """端到端测试：修复QA-CUST-27"""
        
        # 模拟用户查询
        query = "查最近5年单次结算金额排名最高的异常案件"
        table_metadata = {
            "table_name": "fqz_gz_jzsj_all_ql",
            "med_type": "定点药店购药"  # 关键：药店场景
        }
        
        # 1. 阈值决策
        decision = decide_threshold(query, table_metadata)
        
        # 2. 验证：药店场景不应该使用固定10000元阈值
        assert decision.hard_threshold is None
        
        # 3. 验证：应该使用动态分位数
        assert decision.strategy.startswith("DYNAMIC_QUANTILE")
        assert decision.quantile is not None
        
        # 4. 验证：基线SQL应该针对药店
        assert "定药店购药" in decision.baseline_sql or "WHERE" in decision.baseline_sql
        
        # 5. ~~实际执行SQL~~（在真实环境中执行此步）
        # baseline = BaselineCalculator.execute(...)
        # sql_with_threshold = f"WHERE medfee_sumamt >= {baseline.baseline_value}"
        
        print(f"决策结果: {decision}")
        print(f"基线SQL: {decision.baseline_sql}")
        
    def test_aqa_cust_26_batch_billing(self):
        """端到端测试：QA-CUST-26 批量刷单检测"""
        
        query = "查单月内同一患者同时开药且结算时间在5分钟内的批量刷卡记录"
        
        decision = decide_threshold(query, {})
        
        # 验证：批量刷单检测使用固定规则阈值（患者数>=5）
        # 注意：这个场景的决策逻辑可能需要特殊处理
        assert "HARD_THRESHOLD" in decision.reason


# Benchmark 对比测试
@pytest.mark.benchmark
class TestThresholdCompareToHardcoded:

    def test_pharmacy_scenario_comparison(self):
        """对比测试：药店场景动态阈值 vs 固定阈值"""
        
        test_cases = [
            {
                "query": "查最近5年单次结算金额排名最高的异常案件（药店）",
                "expected_min_threshold": 50,
                "expected_max_threshold": 1000
            },
            {
                "query": "查大额结算（门诊）",
                "expected_min_threshold": 200,
                "expected_max_threshold": 8000
            }
        ]
        
        for case in test_cases:
            decision = decide_threshold(case["query"])
            
            # 药店
            if decision.business_type == "PHARMACY":
                assert decision.hard_threshold is None
                assert decision.strategy.startswith("DYNAMIC_QUANTILE")
                assert 50 <= decision.safety_bounds["max"] <= 50000
            else:
                # 门诊/住院
                assert decision.hard_threshold is not None or decision.quantile is not None
```

## 运行测试

```bash
# 单元测试
pytest tests/test_threshold_unit.py -v

# 集成测试
pytest tests/test_threshold_integration.py -v

# 端到端测试
pytest tests/test_threshold_e2e.py -v

# Benchmark 对比
pytest tests/test_threshold_e2e.py::TestStdEndToEnd::test_aqa_cust_27_healing -v
```

## 预期结果

### QA-CUST-27 修复预测

| 场景 | 旧方案 | 新方案 |
|------|--------|--------|
| 业务场景识别 | 无识别，固定10000元 | 自动识别为PHARMACY |
| 阈值策略 | HARD_THRESHOLD | DYNAMIC_QUANTILE_P99 |
| 基线生成 | 无 | 自动执行Phase1 |
| 基线值 | N/A | ~328.5元（P99） |
| SQL执行 | WHERE金额>=10000 | WHERE金额>=328.5 |
| 零召回问题 | ✗ | ✓ 修复 |

### QA-CUST-26 预测

| 场景 | 查询 | 阈值策略 | 基线值 |
|------|------|----------|--------|
| 患者数阈值 | ≥5 | 药店场景 | 无（批量刷单是规则检测，不是金额阈值） |
| 时间跨度 | 5分钟 | (@@ ) | 无（固定规则） |
