"""9 大业务领域插件注册表与统一 CLI 入口。"""

from __future__ import annotations

import sys
from typing import Dict, List

from .cases_part1 import PLUGINS_PART1
from .cases_part2 import PLUGINS_PART2
from .core import DomainPlugin, run_domain

ALL_PLUGINS: Dict[str, DomainPlugin] = {
    plugin.key: plugin for plugin in (*PLUGINS_PART1, *PLUGINS_PART2)
}

SAMPLE_PAYLOADS: Dict[str, Dict] = {
    "customer-service": {"order_id": "ORD-1001", "refund_cents": 19900},
    "sales-crm": {"customer": "示例客户", "list_price": 10000, "discount_rate": 0.85, "batch_size": 1},
    "devops-it": {"env": "staging", "command": "kubectl rollout restart deploy/api"},
    "finance-audit": {
        "rows": [
            {"invoice_id": "F1", "kind": "detail", "cents": 1400},
            {"invoice_id": "F1", "kind": "detail", "cents": 1400},
            {"invoice_id": "F2", "kind": "detail", "cents": 700},
            {"invoice_id": "SUM", "kind": "summary", "cents": 2100},
        ]
    },
    "legal-compliance": {
        "opinion": "依《民法典》相关规定，逾期应提交补正材料。",
        "doc_id": "L2",
        "quote": "五日内提交",
        "sources": {"L1": "申请应在十日内提出", "L2": "补正材料应在五日内提交"},
    },
    "hr": {"candidate": "候选人甲", "criteria": "3年Python后端经验", "policy_version": "2026-v1", "skill_score": 88},
    "procurement": {"vendor": "供应商A", "qty": 10, "unit_price": 2500},
    "healthcare-gov": {
        "sql": "SELECT id, kind, cents FROM claims WHERE kind = 'detail'",
        "rows": [
            {"id": "P1", "kind": "detail", "cents": 1400},
            {"id": "P2", "kind": "detail", "cents": 700},
            {"id": "P3", "kind": "detail", "cents": 1120},
            {"id": "S1", "kind": "summary", "cents": 3220},
        ],
    },
    "ecommerce-content": {"sku": "SKU-001", "copy": "棉质透气，适合日常通勤穿着。"},
}


def main(argv: List[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    target = args[0] if args else "all"
    keys = list(ALL_PLUGINS) if target == "all" else [target]
    for key in keys:
        if key not in ALL_PLUGINS:
            print(f"未知领域: {key}。可选: {', '.join(ALL_PLUGINS)}")
            return 1
        plugin = ALL_PLUGINS[key]
        res = run_domain(plugin, SAMPLE_PAYLOADS[key])
        print(f"[{plugin.key}] {plugin.title} | status={res.status}")
        print(f"  对外回复: {res.public_reply}")
        print(f"  隐藏字段: {', '.join(res.redacted_fields) or '无'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
