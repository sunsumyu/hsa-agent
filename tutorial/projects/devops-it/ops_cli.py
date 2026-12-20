"""独立研发与 IT 运维 Agent 交互式 CLI 演示。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ops_agent_mod", HERE / "ops_agent.py")
assert spec and spec.loader
ops_agent_mod = importlib.util.module_from_spec(spec)
sys.modules["ops_agent_mod"] = ops_agent_mod
spec.loader.exec_module(ops_agent_mod)


def main() -> int:
    db = HERE / "data" / "devops_it_demo.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    agent = ops_agent_mod.DevOpsAgent(db)
    agent.store.seed_demo_data()
    print("研发运维 Agent 已启动（输入 exit 退出，示例服务：payment-api / search-svc）")
    while True:
        try:
            msg = input("\n你: ").strip()
        except EOFError:
            break
        if msg.lower() in ("exit", "quit", ""):
            break
        res = agent.handle_message(session_id="ops-cli", user_id="eng-1", message=msg)
        print(f"Ops [{res.intent} | {res.status}]: {res.public_reply}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
