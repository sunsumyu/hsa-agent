"""
tests/unit/reporting/test_report_renderer_deep_red.py
====================================================
[TDD Red -> Green] 报告终审与结论 Prompt 构造解耦测试：
1. ConclusionPromptBuilder 针对三种业务边界 (受限执行/零发现防守/正向命中) 的提示词构造
2. AuditReportRenderer 六章节标准化拼装测试
3. 敏感字段物理脱敏与边界透明度验证
"""

import pytest
from domains.hsa.reporting.conclusion_prompt_builder import build_conclusion_prompt
from domains.hsa.reporting.report_renderer import AuditReportRenderer, RenderedReport


def test_build_conclusion_prompt_restricted():
    """验证受限执行模式下的 Fail-Closed 提示词防御指引"""
    prompt = build_conclusion_prompt(
        user_question="排查过度诊疗",
        methodology="按频次统计",
        execution_trace=["步骤1: 连接失败"],
        hard_count=0,
        hard_sum=0.0,
        is_restricted=True,
    )
    assert "Fail-Closed" in prompt
    assert "严禁推断业务合规" in prompt
    assert "【执行受限】" in prompt


def test_build_conclusion_prompt_zero_findings():
    """验证零检出情况下的全量扫描基数与违规命中区分说明"""
    prompt = build_conclusion_prompt(
        user_question="排查超量开药",
        methodology="按处方量筛选",
        execution_trace=["步骤1: 全量扫描完成"],
        hard_count=0,
        hard_sum=0.0,
        is_restricted=False,
    )
    assert "时序防守深度" in prompt
    assert "违规异常明细记录为 0 条" in prompt


def test_build_conclusion_prompt_positive_findings():
    """验证正向检出情况下的事实强制对齐指引"""
    prompt = build_conclusion_prompt(
        user_question="排查男性做妇科检查",
        methodology="性别与诊疗项目交叉核验",
        execution_trace=["步骤1: 关联 fqz_fymx_test"],
        hard_count=5,
        hard_sum=12500.0,
        is_restricted=False,
    )
    assert "事实强制对齐" in prompt
    assert "当前发现 5 条记录" in prompt
    assert "12,500.00" in prompt


def test_report_renderer_six_chapters_assembly():
    """验证 AuditReportRenderer 的六章节标准产出"""
    renderer = AuditReportRenderer()
    raw_data = [
        {"psn_no": "P001", "psn_name": "张三", "phone": "13800000000", "medfee_sumamt": 2500.0}
    ]
    report = renderer.render(
        user_question="排查男性结算妇科药品",
        llm_conclusion="经排查发现 1 例男性患者违规结算妇科专属药品。",
        raw_data=raw_data,
        sql_query="SELECT * FROM fqz_fymx_test WHERE gend = '1'",
        table_info="费用明细表",
        total_amount=2500.0,
        finding_count=1,
        audit_metadata={"trace_id": "TR-12345", "model_id": "qwen-max"},
    )
    assert isinstance(report, RenderedReport)
    md = report.markdown
    assert "## 一、审计任务" in md
    assert "## 二、核查口径" in md
    assert "## 三、核查数据发现" in md
    assert "## 四、核查结论" in md
    assert "## 五、风险评级" in md
    assert "## 六、审计可追溯性凭证" in md
    # 敏感字段必须被脱敏或过滤
    assert "13800000000" not in md
    assert "张三" not in md


def test_render_user_default_report_blocks_all_internal_leaks():
    """默认用户报告不得泄露物理表名、英文列名、SQL 源码、Mermaid 源码与内部算力元数据。"""
    renderer = AuditReportRenderer()
    report = renderer.render(
        user_question="帮我筛一下短期内高频反复开取慢病药、累计购药量明显超出常规用药周期的参保人名单",
        llm_conclusion="经核查发现 1 名参保人存在跨机构超周期开药嫌疑。",
        raw_data=[
            {"psn_no": "P100", "fixmedins_code": "H001", "cnt": 8, "medfee_sumamt": 3200.0}
        ],
        sql_query="SELECT psn_no, fixmedins_code, count(*) AS cnt, sum(medfee_sumamt) FROM fqz_gz_jzsj_all_ql GROUP BY psn_no, fixmedins_code",
        sql_history=["SELECT psn_no FROM fqz_gz_jzsj_all_ql"],
        table_info="fqz_gz_jzsj_all_ql",
        total_amount=3200.0,
        finding_count=1,
        methodology="滚动 90 天窗口，同一药品购药频次 >= 6 次",
        audit_metadata={
            "trace_id": "N/A",
            "audit_model_id": "ppio-lightweight",
            "audit_latency_ms": 20425.1,
            "audit_timestamp": 1718000000,
        },
    )
    md = report.markdown
    assert "| 参保人编号 | 定点机构编码 | 记录数 | 医疗总费用 |" in md
    assert "医保结算主记录" in md
    for leaked in (
        "fqz_gz_jzsj_all_ql",
        "SELECT ",
        "psn_no",
        "fixmedins_code",
        "medfee_sumamt",
        "```mermaid",
        "gantt",
        "ppio-lightweight",
        "推理总耗时",
        "SQL 固化留痕",
    ):
        assert leaked not in md, f"默认用户报告泄露内部技术细节: {leaked}"


def test_report_renderer_restricted_renders_error_notice():
    """验证受限/执行失败模式下输出明确错误告知，而不输出《医保专项稽核报告》"""
    renderer = AuditReportRenderer()
    report = renderer.render(
        user_question="按月统计各定点医院的统筹基金支出环比变化",
        llm_conclusion="本次核查未能完成，未取得有效数据结果，因此未产出确切违规结论。尚无法判定是否存在违规。",
        raw_data=[],
        sql_query=None,
        is_restricted=True,
    )
    assert "# ❌ 核查未能完成" in report.markdown
    assert "未生成正式稽核报告" in report.markdown
    assert "医保专项稽核报告" not in report.markdown
    assert report.risk_level == "无法评定"
