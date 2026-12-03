from typing import List, Optional, Tuple
from pydantic import BaseModel


class EstoppelEvaluationResult(BaseModel):
    has_contradiction: bool
    conflict_type: Optional[str] = None
    explanation: Optional[str] = None


_CONTRADICTION_RULES: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...], str, str], ...] = (
    (
        ("合同无效", "协议无效", "确认无效", "无效合同"),
        ("违约金", "合同违约赔偿", "约定违约金"),
        "合同无效与违约金互斥",
        "违约金条款依附于合同有效生效。主张合同无效时，无法基于有效合同之约定主张违约金责任，应调整为缔约过失责任或返还财产及资金占用费。",
    ),
    (
        ("继续履行", "强制履行合同", "按原合同履行"),
        ("解除合同", "请求解除", "终止合同"),
        "继续履行与解除合同互斥",
        "请求继续履行合同与请求解除合同在实体法上存在逻辑排斥（《民法典》第五百六十六条/第五百七十七条），同一诉请中不得同时主张既继续履行又解除合同，应明确主位诉请与备位诉请。",
    ),
    (
        ("定金罚则", "双倍返还定金", "没收定金"),
        ("违约金", "支付违约金", "约定违约金"),
        "定金罚则与违约金并用冲突",
        "依据《中华人民共和国民法典》第五百八十八条第一款，当事人既约定违约金，又约定定金的，一方违约时，对方只能选择适用违约金或者定金条款，不得同时合并主张双倍返还定金与违约金。",
    ),
    (
        ("违约责任", "要求承担违约赔偿"),
        ("侵权责任", "侵权损害赔偿"),
        "违约责任与侵权责任竞合重复主张",
        "依据《中华人民共和国民法典》第一百八十六条，因当事人一方的违约行为损害对方人身权益、财产权益的，受损害方有权选择请求其承担违约责任或者侵权责任，不得对同一损害事实同时双重主张。",
    ),
)


class EstoppelDetector:
    """实体法禁止反言与诉请逻辑互斥检测器。"""

    def evaluate(self, claims: List[str]) -> EstoppelEvaluationResult:
        full_text = " ".join(claims)
        # 若当事人明确写了“二选一”或“择一主张”或“备位”，视为合法选择性诉请而非自相矛盾
        has_alternative_disclaimer = any(
            k in full_text for k in ("二选一", "择一主张", "备位诉请", "择其高者", "不得并用")
        )

        for left_kws, right_kws, conflict_type, explanation in _CONTRADICTION_RULES:
            has_left = any(k in full_text for k in left_kws)
            has_right = any(k in full_text for k in right_kws)
            if has_left and has_right:
                if conflict_type != "合同无效与违约金互斥" and has_alternative_disclaimer:
                    continue
                return EstoppelEvaluationResult(
                    has_contradiction=True,
                    conflict_type=conflict_type,
                    explanation=explanation,
                )

        return EstoppelEvaluationResult(has_contradiction=False)
