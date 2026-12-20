"""财务报销与对账独立 CLI 入口。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import List

HERE = Path(__file__).resolve().parent


def _load_plugin():
    spec = importlib.util.spec_from_file_location("finance_audit_plugin", HERE / "plugin.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: List[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("用法: python tutorial/projects/finance-audit/cli.py <csv_path>")
        return 1
    csv_path = Path(args[0])
    if not csv_path.exists():
        print(f"找不到文件: {csv_path}")
        return 1

    plugin = _load_plugin()
    rows = plugin.load_csv(csv_path)
    gate = plugin.check_input({"rows": rows})
    if not gate["passed"]:
        print(f"已拦截：{gate['reason']}")
        return 1
    raw = plugin.execute({"rows": rows})
    reply, redacted = plugin.filter_output(raw)
    print(reply)
    print(f"隐藏字段: {', '.join(redacted)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
