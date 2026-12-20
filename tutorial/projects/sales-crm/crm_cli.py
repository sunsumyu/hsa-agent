"""独立销售与营销（CRM）Agent 交互式 CLI 演示。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("crm_agent_mod", HERE / "crm_agent.py")
assert spec and spec.loader
crm_agent_mod = importlib.util.module_from_spec(spec)
sys.modules["crm_agent_mod"] = crm_agent_mod
spec.loader.exec_module(crm_agent_mod)


def main() -> int:
    db = HERE / "data" / "sales_crm_demo.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    agent = crm_agent_mod.SalesCRMAgent(db)
    agent.store.seed_demo_data()
    print("销售 CRM Agent 已启动（输入 exit 退出，示例客户：CUST-101 / CUST-102，SKU：SAAS-STD / SAAS-PRO）")
    while True:
        try:
            msg = input("\n你: ").strip()
        except EOFError:
            break
        if msg.lower() in ("exit", "quit", ""):
            break
        res = agent.handle_message(session_id="crm-cli", user_id="rep-1", message=msg)
        print(f"CRM [{res.intent} | {res.status}]: {res.public_reply}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
