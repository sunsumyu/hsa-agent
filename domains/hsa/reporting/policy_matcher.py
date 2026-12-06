"""
app/reporting/policy_matcher.py
================================
[Phase 3] Business policy matching and visualization templates.

Extracted from report_renderer.render() — these 400+ lines of keyword-to-policy
and keyword-to-mermaid mappings were inlined in the render method, making it
impossible to modify policies or visualizations without touching the report
orchestration logic.
"""

from typing import Any, Optional, Tuple, List

from loguru import logger


_POLICY_RULES: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...], str], ...] = (
    (
        ("进销存", "库存倒挂", "负库存", "无中生有", "进货", "销存", "大药房"),
        (),
        "《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条及地方"
        "《定点零售药店服务协议管理办法》有关零售药店药品'进销存'数据真实性、"
        "一致性监管，严禁'无中生有'及串换药品的合规要求",
    ),
    (
        ("重复检查", "检查结果互认", "增强ct", "核磁共振", "大型检查", "卫健委"),
        (),
        "《医疗机构检查检验结果互认管理办法》（国卫医发[2022]2号）有关同级"
        "医疗机构检查结果互认，严禁短期内无指征重复开具大型设备检查的规定，"
        "以及《医疗保障基金使用监督管理条例》第十五条关于严禁过度检查骗取"
        "统筹基金的红线",
    ),
    (
        ("转院", "盈亏临界点", "推诿", "肿瘤", "重症"),
        (),
        "《国家医疗保障局关于印发DRG/DIP支付方式改革三年行动计划的通知》"
        "（医保发[2021]48号）第十二条及地方医保中心关于严禁因单次费用逼近"
        "支付临界点恶意推诿重病/肿瘤患者、故意分解转院逃避支付责任的规定",
    ),
    (
        ("drg", "出院", "分解住院", "再次住院"),
        ("48号",),
        "《国家医疗保障局关于印发DRG/DIP支付方式改革三年行动计划的通知》"
        "（医保发[2021]48号）第十二条关于严防'分解住院'、'挂床住院'等"
        "变相规避支付额度行为的禁止性规定",
    ),
    (
        ("手术", "主刀", "连轴转", "医师", "物理极限"),
        (),
        "《医疗机构手术分级管理办法》（国卫医发[2022]18号）第三十四条关于"
        "严格执行医师手术资质准入、严禁无资质超范围执业的规定，及"
        "《中华人民共和国医师法》第二十二条关于保障医师合理休息、防止"
        "过度疲劳执业的合规红线",
    ),
    (
        ("icu", "重症", "双头", "重复收费", "抢救", "打包"),
        (),
        "《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条第一款"
        "关于定点医药机构应当执行行业标准和诊疗规范、严禁重复计费与套用"
        "项目收费的规定，及《国家基本医疗保险诊疗项目范围》中关于ICU重症"
        "监护及急抢救打包收费项目严禁分拆单独计费的合规细则",
    ),
    (
        ("套保", "家族", "团伙", "药贩子", "手机", "地址"),
        (),
        "《中华人民共和国刑法》第二百六十六条关于以欺诈手段套取社会保险"
        "基金构成医保诈骗罪的刑事司法解释，及《医疗保障基金使用监督管理"
        "条例》第十九条第一款关于严禁使用他人参保凭证（多卡借用/家庭套保）"
        "套取基金的行政处罚基准",
    ),
    (
        ("跨院", "重复开药", "慢病", "特慢病"),
        ("重复开药", "互认"),
        "《医疗保障基金使用监督管理条例》（国务院令[735]号）第十九条及"
        "《国家基本医疗保险用药管理暂行办法》第三十八条关于特慢病参保人"
        "跨院超量重复开药、倒买倒卖医保药品的行政监管红线",
    ),
    (
        ("大额", "排名", "结算金额", "高频", "金额最高", "频繁", "异常案件"),
        (),
        "《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条第二款"
        "关于'以虚构医药服务、伪造医疗文书等方式骗取医保基金'的禁止性规定，"
        "及第二十一条关于'定点医药机构及其工作人员不得串换药品、诊疗项目'"
        "的行政监管红线；另参照《国家医疗保障局关于医疗保障基金智能审核"
        "和监控知识库、规则库管理办法》（医保发[2022]25号）第八条关于"
        "'对大额异常结算数据进行重点监控'的专项稽核要求",
    ),
)

_DEFAULT_POLICY = "《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条第一款"


def match_policies(user_question: str) -> str:
    """
    Match user question keywords to relevant compliance policy citations.
    Returns a semicolon-joined string of applicable policy references.
    """
    q = user_question.lower()
    policies: List[str] = []
    for keywords, excludes, text in _POLICY_RULES:
        if any(kw in q for kw in keywords):
            if excludes and any(ex in p for ex in excludes for p in policies):
                continue
            policies.append(text)
    return "；".join(policies) if policies else _DEFAULT_POLICY


def match_oral_policy(user_question: str) -> str:
    """Additional policy for dental/oral procedures."""
    q = user_question.lower()
    if any(kw in q for kw in ["牙", "拔牙", "口腔", "牙体"]):
        return (
            "；《口腔种植类医疗服务价格项目规范》（医保发[2023]21号）关于口腔"
            "种植服务实行全流程限价及专项治理的合规红线，以及《牙体牙髓病学"
            "诊疗指南》（国卫医发[2022]18号）Art. 4.3 拔牙资质与适应症准入规定"
        )
    return ""


def match_icd_codes(user_question: str) -> str:
    """Return ICD code description for zero-finding boundary blocks.

    仅当提问明确涉及某一诊断/项目编码体系时才返回口径说明；无关提问返回空串，不作声明。
    """
    q = user_question.lower()
    if "牙" in q or "口腔" in q or "拔牙" in q:
        return "牙科诊断编码 K02-K08 配合国家标准 CCHI 牙科手术操作代码 (如 170101001 简单牙拔除术)"
    if "icu" in q or "重症" in q:
        return "重症监护及抢救打包收费项目 (包含指尖血糖、吸痰等基础护理项目代码)"
    if any(kw in q for kw in ["理疗", "康复", "手法", "按摩", "推拿"]):
        return "康复理疗及手法治疗项目编码 (包含推拿、手法治疗、针灸等必须要医生亲自上手项目)"
    if any(kw in q for kw in ["批量", "秒级", "快速", "时序"]):
        return "门诊统筹及常用药品目录编码 (包含村卫生室及定点基层诊所结算项目)"
    if any(kw in q for kw in ["手术", "医师", "物理极限", "主刀", "连轴转", "基准时长"]):
        return "外科三四级大手术分类标志 (包含主刀医师关联代码)"
    if "出院" in q or "drg" in q:
        return "主要诊断编码 (DRG支付分组对碰及48小时入院时空轨迹)"
    if any(kw in q for kw in ["进销存", "库存倒挂", "大药房"]):
        return "定点药店采购入库与销售目录代码 (包含贵重药品进销存明细特征)"
    if "重复检查" in q or "检查" in q:
        return "大型检查设备目录代码 (包含增强CT、核磁共振等项目代码)"
    if "转院" in q:
        return "跨院入院时空轨迹及肿瘤/重症结算代码"
    return ""


def build_zero_finding_boundary(
    user_question: str,
    total_records: Optional[int] = None,
    min_time: Optional[str] = None,
    max_time: Optional[str] = None,
    table_info: Optional[str] = None,
    is_restricted: bool = False,
    include_internal_metadata: bool = True,
) -> str:
    """Build the scan boundary block for zero-finding scenarios.

    只陈述已取得的事实：扫描基数、时间范围与涉及的编码体系；未取得时不作声明。
    敏感度模拟并未实际执行，因此不输出任何模拟条数或「零异常绝对客观」一类的结论。
    """
    facts: List[str] = []
    if min_time or max_time:
        facts.append(f"- **时间覆盖区间**：`{min_time or '未取得'}` 至 `{max_time or '未取得'}`")
    if total_records is not None:
        scan_desc = (
            "物理扫描基数为 0 行"
            if (is_restricted or int(total_records) == 0)
            else f"累计读取并交叉比对 {int(total_records):,} 行物理结算记录"
        )
        facts.append(f"- **物理穿透扫描基数**：{scan_desc}")
    icd_hint = match_icd_codes(user_question)
    if icd_hint:
        facts.append(f"- **诊断/项目编码口径**：{icd_hint}")
    facts.append(f"- **核查数据范围**：{table_info or '医保结算主记录'}（当前核查口径下未检出异常记录）")
    heading = "### 🛡️ 物理数据扫描边界" if include_internal_metadata else "### 📋 核查覆盖范围说明"
    return "\n\n" + heading + "\n" + "\n".join(facts)


# 报告中最多披露的判定条件条数
_MAX_THRESHOLD_FACTS = 6
# 作为基线使用的统计函数名前缀（分位数 / 中位数 / 标准差）
_BASELINE_FUNC_PREFIXES = ("quantile", "percentile", "median", "stddev")


def _parse_sql(sql_query: Optional[str]) -> Optional[Any]:
    """以 ClickHouse 方言解析 SQL；解析失败返回 None，调用方据此不作任何声明。"""
    if not sql_query:
        return None
    try:
        import sqlglot

        return sqlglot.parse_one(sql_query, read="clickhouse")
    except Exception as exc:
        logger.debug(f"[PolicyMatcher] SQL parse skipped: {type(exc).__name__}")
        return None


def _is_numeric_side(side: Any) -> bool:
    """判定比较式一侧是否为数值语义（数值字面量、字段或聚合），排除字符串/日期字面量。"""
    from sqlglot import exp

    if isinstance(side, exp.Neg):
        return _is_numeric_side(side.this)
    if isinstance(side, exp.Literal):
        return bool(side.is_number)
    return isinstance(side, (exp.Column, exp.AggFunc))


def extract_threshold_facts(sql_query: Optional[str]) -> List[str]:
    """
    从 SQL 的 WHERE / HAVING 中提取「字段或其聚合 与数值比较」的判定条件原文。

    只返回可从本次执行 SQL 原文复核的事实（如 `det_item_fee_sumamt > 1000`），
    供报告披露判定口径；解析失败或无比较条件时返回空列表。
    """
    from sqlglot import exp

    parsed = _parse_sql(sql_query)
    if parsed is None:
        return []
    facts: List[str] = []
    for clause in parsed.find_all(exp.Where, exp.Having):
        for comparison in clause.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE):
            if not (_is_numeric_side(comparison.left) and _is_numeric_side(comparison.right)):
                continue
            fact = comparison.sql(dialect="clickhouse")
            if fact not in facts:
                facts.append(fact)
    return facts[:_MAX_THRESHOLD_FACTS]


def describe_statistical_baseline(sql_query: Optional[str]) -> str:
    """提取 SQL 中作为基线使用的统计函数原文；无则返回空串。"""
    from sqlglot import exp

    parsed = _parse_sql(sql_query)
    if parsed is None:
        return ""
    baselines: List[str] = []
    for node in parsed.find_all(exp.AggFunc):
        text = node.sql(dialect="clickhouse")
        if text.lower().startswith(_BASELINE_FUNC_PREFIXES) and text not in baselines:
            baselines.append(text)
    return "、".join(f"`{item}`" for item in baselines[:3])


def build_positive_finding_boundary(
    user_question: str,
    sql_query: Optional[str],
    finding_count: int,
) -> str:
    """
    Build the transparency block for POSITIVE finding scenarios.

    只披露可从本次执行 SQL 原文复核的判定口径；不输出任何未经实际计算的阈值数值，
    也不输出未经实际执行的敏感度模拟条数或「阈值设定合理」一类的结论。
    """
    lines: List[str] = []
    facts = extract_threshold_facts(sql_query)
    if facts:
        lines.append("- **判定条件（取自本次执行 SQL，可复核）**：" + "；".join(f"`{fact}`" for fact in facts))
    baseline = describe_statistical_baseline(sql_query)
    if baseline:
        lines.append(f"- **统计基线**：{baseline}，由 SQL 在查询时实时计算")
    icd_hint = match_icd_codes(user_question)
    if icd_hint:
        lines.append(f"- **诊断/项目编码口径**：{icd_hint}")
    if not lines:
        return ""
    lines.append(
        f"- 以上口径对应本次命中 **{finding_count} 条**；阈值敏感度未做实际模拟，故不作稳定性结论。"
    )
    return "\n\n### 🛡️ 判定口径透明化\n" + "\n".join(lines)


def match_visualization(user_question: str, finding_count: int) -> str:
    """
    Return a Mermaid visualization block matching the audit topic.
    [Matt Pocock Deep Module] Delegates to `visualization_templates`.
    """
    from domains.hsa.reporting.visualization_templates import render_audit_visualization
    return render_audit_visualization(user_question, finding_count)


def build_actionable_steps(*, include_internal_metadata: bool = False) -> str:
    """Return the actionable remediation and audit recommendation block."""
    admin_steps = (
        "\n\n### 📋 现场稽核与整改建议\n"
        "1. **定向现场核查与档案抽查**：\n"
        "   - 针对高频异常开药或超常规购药量的参保人及关联定点医药机构，调取处方明细、购药凭证与就诊记录，"
        "核实是否存在无指征重复开药、药品转卖或虚假就医等情形。\n"
        "   - 针对异常结算的定点医药机构科室，核对电子病历与实际诊疗/护理执行记录，依据查实结果追回违规医保基金。"
    )
    if not include_internal_metadata:
        return admin_steps
    return (
        "\n\n### 📋 立即可执行的整改与现场稽核建议 (Actionable Next Steps)\n"
        "1. **【技术侧】部署时域滑动防守策略**：建议在 HSA 后端智能稽核规则链中"
        "部署滑动窗口 (Sliding Window) 滚动探测引擎。将原有固定结算周期的判定规则，"
        "升级为针对参保人 `setl_time` 的连续 30 天滚动结算金额上限监控，"
        "全面拦截'骑缝购药'等时序逃逸行为。\n"
        "2. **【行政侧】实施定向现场'飞检'与档案抽查**：\n"
        "   - 针对近半年累计慢病购药金额排名全区前 10% 的医保账户，联动社区卫生"
        "服务中心或定点零售药店，开展面对面原病病历与现场身份确认。\n"
        "   - 针对频繁出现'打包计费'的大型三甲医疗机构 ICU 科室，调取指定结算批次"
        "对应的电子病历纸质护理记录单，核对实际吸痰或指尖测血糖的执行频次，"
        "确保医保基金打包费用的真实履行。"
    )

