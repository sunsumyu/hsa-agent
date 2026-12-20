"""独立客服与售后 Agent 命令行交互演示入口。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from agent import CustomerServiceAgent


def main() -> int:
    db_path = HERE / "data" / "customer_service_demo.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    agent = CustomerServiceAgent(db_path)
    agent.orders.seed_demo_orders()

    print("客服与售后 Agent 已启动（输入 exit 退出，示例订单：ORD-1001 / ORD-1002 / ORD-1003 / ORD-1004）")
    session_id = "cli-demo"
    user_id = "u1"
    while True:
        try:
            msg = input("\n你: ").strip()
        except EOFError:
            break
        if msg.lower() in ("exit", "quit", ""):
            break
        res = agent.handle_message(session_id=session_id, user_id=user_id, message=msg)
        print(f"客服 [{res.intent} | {res.status}]: {res.public_reply}")
        if res.ticket_id:
            print(f"  -> 已生成人工工单 #{res.ticket_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
