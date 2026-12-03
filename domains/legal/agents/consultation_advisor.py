"""
domains/legal/agents/consultation_advisor.py
============================================
诉前协商咨询与纠纷调解顾问引擎（LLM 策略推理 + 确定性诉前谈判博弈与沟通模版兜底）。
覆盖：纠纷法律关系定性、博弈筹码评估、微信/短信取证催告话术、诉前调解与和解协议设计。
"""

from __future__ import annotations

from typing import Any, Dict, Tuple
from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.agents.llm_client import ainvoke_legal_text
from domains.legal.gates.legal_calculators import build_quantitative_summary
from domains.legal.registry.law_grounding import audit_and_append_citations


_CONSULTATION_SYSTEM_PROMPT = """你是一名中国顶尖律所资深民商事诉讼与争议解决谈判专家。请针对用户提出的纠纷困境，提供一套兼具“法律硬度”与“协商智慧”的诉前调解与谈判解决方案。
输出结构要求：
1. 第一行以 `## 💬 【诉前协商与调解方案】` 开头。
2. 【纠纷法律关系与维权筹码诊断】：明确案由归属、现有证据优势与证据漏洞、诉讼成本（时间/金钱/保全）与胜诉概率预判。
3. 【阶梯式谈判破局策略】：
   - 阶段一（缓兵取证）：如何以协商为掩护，通过聊天记录让对方自认欠款/违约事实，补强证据链并中断诉讼时效。
   - 阶段二（法律施压）：如何适度亮明诉讼底牌与诉前财产保全威慑（冻结微信/银行账户、承担律师费违约金）。
   - 阶段三（和解闭环）：推荐“人民调解协议 + 法院司法确认”（零诉讼费直接赋予强制执行力）。
4. 【开箱即用微信/短信催告沟通模板】：给出可直接复制粘贴的阶梯式沟通话术（温和核账版、严肃最后通牒版）。
5. 【分期还款和解协议核心红线条款】（加速到期、违约追加保证人等）。"""


_CONSULTATION_SCENARIOS: Tuple[Tuple[Tuple[str, ...], str, str, str], ...] = (
    (
        ("借", "欠", "借条", "借贷", "借款", "还款", "利息", "欠钱", "还钱", "债务"),
        "民间借贷 / 个人欠款清收",
        "借条原件、银行/微信转账回单、催款聊天记录",
        "核实对方真实偿债能力与财产线索，以'核对账目明细'为由让对方在微信中明确承认欠款本息数额与延期承诺，完成诉讼时效中断与债务自认固定。",
    ),
    (
        ("租房", "房东", "租客", "押金", "退租", "水管"),
        "房屋租赁退租与押金返还纠纷",
        "租赁合同、押金收条、房屋交接清点照片/视频、退租水电气结清凭据",
        "拍照固定房屋完好交接现状与水电气表底数，通过微信书面发出《房屋交接及押金退还确认单》，限期3日内核对退还。",
    ),
    (
        ("工资", "离职", "辞退", "开除", "加班", "赔偿金", "裁员"),
        "劳动仲裁前劳资谈判与离职补偿",
        "劳动合同、工资流水、考勤打卡记录、钉钉/企微工作安排记录、违法解除通知书",
        "保持常态履职，切勿旷工；全程录音并书面固定用人单位单方解除意图，测算经济补偿金（N或2N+1）及未结工资加班费底牌。",
    ),
    (
        ("货款", "买卖", "不结账", "拖欠", "供货", "产品瑕疵"),
        "商事买卖合同货款催收",
        "采购合同/订单、送货单/签收回执原件、增值税对账单、催款邮件/微信记录",
        "利用季度/年末对账契机，促使对方在《债权债务对账确认函》上加盖公章或财务章，锁定最终欠款数额与付款截止日。",
    ),
)

_DEFAULT_CONSULTATION_SCENARIO = (
    "民商事合同履约与违约维权",
    "合同正本、履约通知、支付凭证、违约事实客观留痕",
    "全面梳理双方履行节点，固定对方违约具体时间点与事实依据，发出正式履约催告。",
)

_CONSULTATION_FALLBACK_TEMPLATE = """## 💬 【诉前协商与调解方案】

> **纠纷归类**: `{focus_title}` · **核心目标**: 以打促和 · 留痕取证 · 零成本赋予执行力

### 📊 一、维权筹码与法律风险诊断
1. **核心证据现状与补强点**:
   - 关键凭证: `{key_evidence}`；
   - ⚠️ **高危漏洞**: 若此前仅有口头催款、无书面承诺，诉讼时效（民法典第188条3年）可能处于临界或争议状态，必须在首轮协商中先“**套话取证**”。
2. **诉讼成本与利弊权衡**:
   - 走全流程一审、二审耗时约 3~6 个月，需预交诉讼费、财产保全担保费；
   - 诉前协商策略应秉承“**表面友好协商、暗中锁死证据、保留保全威慑**”。

---

### ♟️ 二、阶梯式谈判博弈与破局推进表
- 🟢 **第一阶段：以和对账，锁定自认（Day 1 ~ Day 3）**
  - {step1_action}
  - 切忌一上来就粗暴言语威胁，避免对方直接拉黑失联。
- 🟡 **第二阶段：合规施压，限期通牒（Day 4 ~ Day 7）**
  - 发送正式律师函或通牒通知，告知违约金、诉讼费、保全费均将转嫁给违约方承担；
  - 重点提示：“**一旦立案将同步申请诉前财产保全，微信钱包、银行卡及名下车辆将面临司法冻结，影响企业资信与个人征信**”。
- 🔴 **第三阶段：和解闭环与执行力赋予（签署协议）**
  - 若对方同意分期还款，**严禁仅口头协议**！
  - **最佳落地途径**: 双方签署《还款和解协议》后，共同前往街道/法院**特邀人民调解委员会**办理调解，并当场向人民法院申请**【司法确认】**。
  - 💡 **优势**: **完全免收法院诉讼费**；一旦对方后续任何一期逾期，凭司法确认裁定书**可直接向法院申请强制执行，无需再耗时开庭打官司！**

---

### 📱 三、可直接复制的阶梯式沟通模版 (微信/短信)

#### 模板一：温和核账与债务锁定话术 (适用于首轮沟通·中断时效)
```text
【账目核对与还款沟通】
XX总/XX：
你好！我们之前于____年____月____日达成的款项（金额共计人民币______元），双方原约定于____年____月____日前结清。
考虑到近期大家都有资金周转压力，我也一直充分理解。但近期我这边也有几笔重要开支急需安排，特意和你核对一下：
请确认截至目前尚欠本金______元是否无误？你计划在这周五之前还是下周初先安排第一笔周转还款？请回复明确一下具体日期，我也好提前做好资金规划，感谢配合！
```

#### 模板二：严正最后通牒话术 (适用于对方推诿赖账·促和施压)
```text
【郑重告知与诉前通牒】
XX：
关于你拖欠的款项共计人民币______元，自到期至今我已给予充分的宽限期与多次友好沟通，但你至今未见实际还款行动。
现特此郑重通知你：
1. 请于____年____月____日17:00前将上述款项足额转入我的指定账户；
2. 若在上述截止期限前仍未付款，我的委托律师将立即向人民法院提起诉讼并同步提交【诉前财产保全申请】，依法冻结你名下所有银行账户、微信钱包及不动产；
3. 届时不仅本金，合同约定的逾期违约金以及我方支出的全部诉讼费、保全费和律师费均将依法由你承担，且法院执行失信记录将直接影响你的征信与日常消费。
望你审慎权衡，在最后期限前解决款项，切勿自误！
```

---

### 📝 四、分期还款和解协议“三大防坑红线条款”
1. **加速到期条款**: “若借款人/债务人未能在任何一期约定期限内足额清偿当期款项的，出借人有权宣布全部剩余债务立即到期，并就全部未受偿本息向法院申请强制执行或提起诉讼。”
2. **维权费用自愿承担**: “债务人承诺，因其违约导致债权人维权所发生的一切诉讼费、律师费、保全保函费、公证费，均由债务人全额赔偿。”
3. **增加保证人或抵质押物**: 如对方要求较长分期，必须要求其配偶、父母或关联公司作为**连带责任保证人**在协议上共同签字。"""


def _resolve_consultation_scenario(prompt: str) -> Tuple[str, str, str]:
    """根据咨询描述匹配纠纷归类、核心凭证与首轮谈判话术动作。"""
    for kws, focus_title, key_evidence, step1_action in _CONSULTATION_SCENARIOS:
        if any(kw in prompt for kw in kws):
            return focus_title, key_evidence, step1_action
    return _DEFAULT_CONSULTATION_SCENARIO


class ConsultationAdvisor:
    """诉前协商咨询与纠纷调解顾问引擎"""

    def advise_fallback(self, prompt: str) -> str:
        focus_title, key_evidence, step1_action = _resolve_consultation_scenario(prompt)
        return _CONSULTATION_FALLBACK_TEMPLATE.format(
            focus_title=focus_title,
            key_evidence=key_evidence,
            step1_action=step1_action,
        )

    async def aadvise(self, prompt: str) -> Tuple[str, Dict[str, Any]]:
        metrics = extract_case_metrics(prompt)
        quant_summary = build_quantitative_summary("诉前协商", metrics)
        user_prompt = f"请针对以下纠纷咨询提供专业的诉前协商与调解方案：\n\n```text\n{prompt}\n```"
        text, usage = await ainvoke_legal_text(_CONSULTATION_SYSTEM_PROMPT, user_prompt)
        base_text = text if text else self.advise_fallback(prompt)
        if quant_summary and "确定性司法定量测算清单" not in base_text:
            base_text = f"{base_text.rstrip()}\n\n{quant_summary}"
        audited, _ = audit_and_append_citations(
            base_text, [], contract_date=metrics.get("contract_date")
        )
        return audited, usage


consultation_advisor = ConsultationAdvisor()
