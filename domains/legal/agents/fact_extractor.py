"""
domains/legal/agents/fact_extractor.py
======================================
案情事实与证据凭证抽取器（LLM 语义抽取 + 确定性防幻觉兜底）。
严格区分"当事人陈述提及（待提交核验）"与"已实际提交/质证"，防止无中生有。
"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Dict, List, Optional, Tuple
from domains.legal.gates.lpr_table import normalize_date_str
from domains.legal.state.case_state import CaseFact, EvidenceItem
from domains.legal.agents.llm_client import ainvoke_legal_json


_NEGATION_RE = re.compile(r"(?:无|没有|未|缺少|缺失|丢失|无法提供|拿不出)[^，。；,.]{0,8}")
_SUBMITTED_HINTS = (
    "已提交", "已上传", "已补充", "补充提交", "附上", "附有", "提交了原件", "经质证", "已核验",
    "【证据", "【借条", "【欠条", "【银行", "电子回单", "回单编号", "签字捺印", "送货签收单", "转账附言",
    "聊天记录", "单据编号"
)

_FACT_SYSTEM_PROMPT = """你是一名严谨的中国民商事审判书记员与证据审查专家。请从当事人的陈述与出具的凭证文本中抽取客观事实与证据状态，并严格遵守防幻觉规则：
1. 只能抽取文本中明确陈述或出具的事实，严禁脑补未提及的时间、金额或凭证。
2. 严格区分"仅口头陈述提及"与"已出具/提交证据文本"：
   - 如果用户仅口头单方主张"有借条""留有银行回单""双方有转账记录"，但并未出具具体的凭证文本内容，必须将 submission_status 设为 "仅口头陈述提及（待提交）"，authenticity_level 设为 "存疑"。
   - 如果用户出具了具体的票据凭证文本（如载有出借人/借款人、借款条款、签字捺印的借条文本，或载有回单编号、付款人、收款人、转账金额与附言的银行电子回单，或微信催款记录文本，或送货签收单等），或明确表示"已提交原件/出具凭证文本/经质证确认"，必须将 submission_status 设为 "已提交原件/核验"，authenticity_level 设为 "高"，并提取其关键证明要素。
3. 遇到否定句（如"没有转账记录""无借条""无法提供收条""拿不出合伙协议"），严禁生成该证据项！必须将该项列入 missing_evidence。

请严格返回如下 JSON 格式：
{
  "facts": [
    {"narrative": "客观事实陈述", "fact_time": "YYYY-MM-DD或null", "is_disputed": true}
  ],
  "evidence": [
    {
      "title": "证据名称（如：招商银行电子回单、借条原件文本）",
      "evidence_type": "书证|电子数据|视听资料|证人证言|当事人陈述",
      "content_summary": "待证明内容及关键记载（如收款人、金额、附言、借款人签字）",
      "amount": null,
      "authenticity_level": "存疑|中|高",
      "submission_status": "仅口头陈述提及（待提交）|已提交原件/核验|缺失/待补充"
    }
  ],
  "missing_evidence": ["缺失或需补充提交的关键凭证清单（若已提交相应凭证原件文本，此处应为空数组）"],
  "metrics": {
    "contract_date": "YYYY-MM-DD或null",
    "due_date": "YYYY-MM-DD或null",
    "filing_date": "YYYY-MM-DD或null",
    "demand_dates": ["YYYY-MM-DD"],
    "principal_cny": null,
    "annual_interest_rate_pct": null,
    "disguised_fee_rate_pct": null
  }
}"""

_DATE_TOKEN_RE = re.compile(r"(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)")
_DUE_PREFIX_RE = re.compile(
    r"(?:到期日|还款日|应当给付[^，。；]{0,6}|离职日|解除日|知道转租[^，。；]{0,6})\s*[:：为是在于]?\s*(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)"
)
_DUE_SUFFIX_RE = re.compile(
    r"(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)\s*(?:到期|届满|离职|解除|应当付款|应当归还)"
)
_TERM_RE = re.compile(r"(?:借期|借款期限|期限)\s*(\d+(?:\.\d+)?)\s*(年|个月)")
_FILING_BEFORE_RE = re.compile(
    r"(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)\s*(?:向法院|依法)?(?:起诉|提起诉讼|立案|申请仲裁)"
)
_FILING_AFTER_RE = re.compile(
    r"(?:起诉日|立案日|申请仲裁日|起诉时间)\s*[:：为是在于]?\s*(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)"
)
_CONTRACT_DATE_RE = re.compile(
    r"(?:(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?)\s*(?:签订|出具|立有|借款|入职|签署))|"
    r"(?:(?:合同成立日|签订日|借款日|入职日)\s*[:：为是在于]?\s*(\d{4}[年\-\./]\d{1,2}(?:[月\-\./]\d{1,2}日?)?))"
)
_DEMAND_KWS = ("催告", "催款", "催讨", "对账", "自认", "律师函", "中断")
_AMOUNT_RE = re.compile(r"(?:本金|借款|贷款|金额|货款|工程款|赔偿|欠款)?\s*(\d+(?:\.\d+)?)\s*(万(?:元)?|元)")
_ANNUAL_RATE_RE = re.compile(r"年(?:利(?:率)?|息|化)\s*(?:为|按|约|达|[:：])?\s*(\d+(?:\.\d+)?)%")
_MONTHLY_RATE_RE = re.compile(r"月(?:利(?:率)?|息)\s*(?:为|按|约|[:：])?\s*(\d+(?:\.\d+)?)%")
_FEE_MONTHLY_RE = re.compile(r"(?:每月|月)(?:服务费|咨询费|管理费|手续费|居间费)\s*(?:为|按|约|[:：])?\s*(\d+(?:\.\d+)?)%")
_FEE_ANNUAL_RE = re.compile(r"(?:年|年化)(?:服务费|咨询费|管理费|手续费|居间费)\s*(?:为|按|约|[:：])?\s*(\d+(?:\.\d+)?)%")


def _add_term_to_date(base_date_str: str, value: float, unit: str) -> Optional[str]:
    """根据起算日期与借期（年/月）推导到期日期。"""
    try:
        dt = datetime.strptime(base_date_str, "%Y-%m-%d")
        months = int(round(value * 12)) if unit == "年" else int(round(value))
        total_month = (dt.year * 12 + (dt.month - 1)) + months
        new_year, new_month0 = divmod(total_month, 12)
        new_day = min(dt.day, 28)
        return f"{new_year:04d}-{new_month0 + 1:02d}-{new_day:02d}"
    except ValueError:
        return None


def _extract_dates_metrics(text: str) -> Dict[str, Any]:
    """提取合同成立日、到期日、起诉日与催告中断日期清单。"""
    all_dates = [d for d in (normalize_date_str(m.group(1)) for m in _DATE_TOKEN_RE.finditer(text)) if d]

    contract_date: Optional[str] = None
    m_contract = _CONTRACT_DATE_RE.search(text)
    if m_contract:
        contract_date = normalize_date_str(m_contract.group(1) or m_contract.group(2))
    elif all_dates:
        contract_date = all_dates[0]

    due_date: Optional[str] = None
    m_due = _DUE_PREFIX_RE.search(text) or _DUE_SUFFIX_RE.search(text)
    if m_due:
        due_date = normalize_date_str(m_due.group(1))
    else:
        m_term = _TERM_RE.search(text)
        if m_term and contract_date:
            due_date = _add_term_to_date(contract_date, float(m_term.group(1)), m_term.group(2))

    filing_date: Optional[str] = None
    m_file = _FILING_BEFORE_RE.search(text) or _FILING_AFTER_RE.search(text)
    if m_file:
        filing_date = normalize_date_str(m_file.group(1))

    demand_dates: List[str] = []
    for clause in re.split(r"[，。；\n]+", text):
        if not any(kw in clause for kw in _DEMAND_KWS):
            continue
        for m in _DATE_TOKEN_RE.finditer(clause):
            norm = normalize_date_str(m.group(1))
            if not norm:
                continue
            if due_date and norm <= due_date:
                continue
            if contract_date and norm == contract_date:
                continue
            if norm not in demand_dates:
                demand_dates.append(norm)

    return {
        "contract_date": contract_date,
        "due_date": due_date,
        "filing_date": filing_date,
        "demand_dates": demand_dates,
    }


def extract_case_metrics(text: str) -> Dict[str, Any]:
    """确定性抽取案情中的关键日期、本金、约定利率与变相服务费率。"""
    raw = text or ""
    metrics = _extract_dates_metrics(raw)

    principal_cny: Optional[float] = None
    m_amt = _AMOUNT_RE.search(raw)
    if m_amt:
        val = float(m_amt.group(1))
        principal_cny = round(val * 10000.0 if "万" in m_amt.group(2) else val, 2)

    annual_rate: Optional[float] = None
    m_ann = _ANNUAL_RATE_RE.search(raw)
    if m_ann:
        annual_rate = round(float(m_ann.group(1)), 4)
    else:
        m_mon = _MONTHLY_RATE_RE.search(raw)
        if m_mon:
            annual_rate = round(float(m_mon.group(1)) * 12.0, 4)

    fee_rate = 0.0
    m_fee_m = _FEE_MONTHLY_RE.search(raw)
    m_fee_a = _FEE_ANNUAL_RE.search(raw)
    if m_fee_a:
        fee_rate = round(float(m_fee_a.group(1)), 4)
    elif m_fee_m:
        fee_rate = round(float(m_fee_m.group(1)) * 12.0, 4)

    metrics["principal_cny"] = principal_cny
    metrics["annual_interest_rate_pct"] = annual_rate
    metrics["disguised_fee_rate_pct"] = fee_rate if fee_rate > 0 else None
    return metrics


def _is_negated(text: str, keyword: str) -> bool:
    for m in re.finditer(re.escape(keyword), text):
        prefix = text[max(0, m.start() - 10) : m.start()]
        if not _NEGATION_RE.search(prefix):
            return False
    return True


def _has_keyword_affirmatively(text: str, keywords: Tuple[str, ...]) -> bool:
    return any((kw in text) and not _is_negated(text, kw) for kw in keywords)


_EVIDENCE_EXTRACTION_RULES: Tuple[Dict[str, Any], ...] = (
    {
        "kws": ("转账", "流水", "回单", "汇款"),
        "missing_kws": ("转账", "流水", "回单", "现金交付"),
        "missing_msg": "银行转账流水 / 收款收据原件（当前缺乏资金实际交付凭证）",
        "title_unsubmitted": "银行转账凭单（陈述提及）",
        "title_submitted": "银行转账凭单",
        "evidence_type": "电子数据",
        "summary": "待核验出借人/付款方资金交付流水事实",
    },
    {
        "kws": ("借条", "欠条", "借款协议", "买卖合同", "合同"),
        "missing_kws": ("借条", "欠条", "协议", "合同"),
        "missing_msg": "借条 / 书面合同原件",
        "title_unsubmitted": "借据/合同文本（陈述提及）",
        "title_submitted": "借据/合同原件",
        "evidence_type": "书证",
        "summary": "待核验双方合意及权利义务条款",
    },
    {
        "kws": ("微信", "聊天记录", "催款"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "微信催款及债务确认记录",
        "title_submitted": "微信催款及债务确认记录",
        "evidence_type": "电子数据",
        "summary": "当事人沟通记录（证明还款催告与诉讼时效中断）",
    },
    {
        "kws": ("送货", "签收", "收货单", "入库单"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "物资送货签收单",
        "title_submitted": "物资送货签收单",
        "evidence_type": "书证",
        "summary": "买卖合同履行（货物送达及收货方盖章签收）",
    },
    {
        "kws": ("事故认定", "交警认定", "医疗费发票", "伤残鉴定", "交强险", "保单"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "交通事故责任认定书及医疗损害鉴定材料",
        "title_submitted": "交通事故责任认定书及医疗损害鉴定材料",
        "evidence_type": "书证",
        "summary": "证明侵权事实、交警责任划分比例、保险承保情况及人身损害诊疗支出",
    },
    {
        "kws": ("租赁合同", "租房合同", "押金收据", "押金收条", "退租交接", "房屋交接", "钥匙移交"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "房屋租赁合同及退租交接凭据",
        "title_submitted": "房屋租赁合同及退租交接凭据",
        "evidence_type": "书证",
        "summary": "证明租赁关系成立、押金交付、租期解除通知及房屋实际腾退交付状态",
    },
    {
        "kws": ("竣工验收", "工程结算", "工程价款审核", "实际施工人", "挂靠"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "建设工程施工与竣工结算审核资料",
        "title_submitted": "建设工程施工与竣工结算审核资料",
        "evidence_type": "书证",
        "summary": "证明建设工程五方验收合格、审定工程总造价及发承包人欠款数额",
    },
    {
        "kws": ("代发工资", "工资流水", "钉钉打卡", "考勤记录", "解除通知", "离职证明", "移出工作群"),
        "missing_kws": (),
        "missing_msg": "",
        "title_unsubmitted": "劳动关系存续与单方解除用工凭证",
        "title_submitted": "劳动关系存续与单方解除用工凭证",
        "evidence_type": "电子数据",
        "summary": "证明事实劳动关系用工事实、发放工资标准及单方违法辞退事实",
    },
)


def _evaluate_evidence_rules(
    text: str, is_submitted: bool
) -> Tuple[List[EvidenceItem], List[str]]:
    """按声明式规则列表提取肯定陈述证据及缺失项。"""
    sub_status = "已提交原件/核验" if is_submitted else "仅口头陈述提及（待提交）"
    auth_level = "中" if is_submitted else "存疑"
    evidence_list: List[EvidenceItem] = []
    missing_list: List[str] = []

    for rule in _EVIDENCE_EXTRACTION_RULES:
        if _has_keyword_affirmatively(text, rule["kws"]):
            evidence_list.append(EvidenceItem(
                evidence_id=f"EVD-{len(evidence_list)+1:02d}",
                title=rule["title_submitted"] if is_submitted else rule["title_unsubmitted"],
                evidence_type=rule["evidence_type"],
                content_summary=rule["summary"],
                authenticity_level=auth_level,
                submission_status=sub_status,
            ))
        elif rule["missing_kws"] and any(k in text for k in rule["missing_kws"]):
            missing_list.append(rule["missing_msg"])
    return evidence_list, missing_list


class FactExtractor:
    def extract_with_missing(self, text: str) -> Tuple[List[CaseFact], List[EvidenceItem], List[str]]:
        is_submitted = any(h in text for h in _SUBMITTED_HINTS)
        evidence_list, missing_list = _evaluate_evidence_rules(text, is_submitted)

        if not is_submitted and evidence_list:
            missing_list.append("上述陈述提及凭证的扫描件/原件核验材料")

        facts_list = [
            CaseFact(
                fact_id="FACT-01",
                narrative=text.strip(),
                evidence_anchors=[e.evidence_id for e in evidence_list],
            )
        ]
        return facts_list, evidence_list, missing_list

    def extract_metrics(self, text: str) -> Dict[str, Any]:
        """提取可供符号门禁直接计算的结构化日期与金额利率指标。"""
        return extract_case_metrics(text)

    def extract(self, text: str) -> Tuple[List[CaseFact], List[EvidenceItem]]:
        facts, evidence, _ = self.extract_with_missing(text)
        return facts, evidence

    async def aextract(self, text: str) -> Tuple[List[CaseFact], List[EvidenceItem], List[str], Dict[str, Any]]:
        data, usage = await ainvoke_legal_json(_FACT_SYSTEM_PROMPT, f"当事人案情陈述：\n{text}")
        if not data or not isinstance(data.get("facts"), list):
            facts, evidence, missing = self.extract_with_missing(text)
            return facts, evidence, missing, usage

        evidence_list: List[EvidenceItem] = []
        valid_types = {"书证", "电子数据", "视听资料", "证人证言", "当事人陈述"}
        valid_auth = {"高", "中", "存疑"}
        valid_sub = {"已提交原件/核验", "仅口头陈述提及（待提交）", "缺失/待补充"}

        for raw_ev in data.get("evidence", []) or []:
            if not isinstance(raw_ev, dict) or not raw_ev.get("title"):
                continue
            ev_type = raw_ev.get("evidence_type", "书证")
            if ev_type not in valid_types:
                ev_type = "书证"
            sub = raw_ev.get("submission_status", "仅口头陈述提及（待提交）")
            if sub not in valid_sub:
                sub = "仅口头陈述提及（待提交）"
            auth = raw_ev.get("authenticity_level", "存疑")
            if auth not in valid_auth:
                auth = "存疑"
            # 硬性防幻觉兜底：未实际提交时不得标为"高"
            if sub != "已提交原件/核验" and auth == "高":
                auth = "存疑"

            evidence_list.append(EvidenceItem(
                evidence_id=f"EVD-{len(evidence_list)+1:02d}",
                title=str(raw_ev["title"]),
                evidence_type=ev_type,
                content_summary=str(raw_ev.get("content_summary", "待质证核验")),
                authenticity_level=auth,
                submission_status=sub,
            ))

        facts_list: List[CaseFact] = []
        for raw_f in data.get("facts", []) or []:
            if not isinstance(raw_f, dict) or not raw_f.get("narrative"):
                continue
            facts_list.append(CaseFact(
                fact_id=f"FACT-{len(facts_list)+1:02d}",
                narrative=str(raw_f["narrative"]),
                fact_time=raw_f.get("fact_time"),
                evidence_anchors=[e.evidence_id for e in evidence_list],
                is_disputed=bool(raw_f.get("is_disputed", False)),
            ))

        if not facts_list:
            facts_list = [CaseFact(fact_id="FACT-01", narrative=text.strip())]

        missing = [str(m) for m in (data.get("missing_evidence") or []) if m]
        return facts_list, evidence_list, missing, usage


fact_extractor = FactExtractor()

