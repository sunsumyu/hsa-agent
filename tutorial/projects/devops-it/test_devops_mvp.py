"""`devops-it` 独立 MVP 接缝测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("devops_service_mvp", HERE / "devops_service.py")
assert spec and spec.loader
ops = importlib.util.module_from_spec(spec)
sys.modules["devops_service_mvp"] = ops
spec.loader.exec_module(ops)


def test_dangerous_commands_are_blocked():
    for bad in ("rm -rf /var/data", "DROP TABLE users", "truncate table logs", "chmod 777 /etc"):
        res = ops.evaluate_ops_command(env="staging", command=bad)
        assert res["status"] == "blocked", bad


def test_prod_mutation_requires_oncall_approval_while_readonly_passes():
    ro = ops.evaluate_ops_command(env="prod", command="kubectl get pods -n app")
    assert ro["status"] == "done"

    pending = ops.evaluate_ops_command(env="prod", command="kubectl rollout restart deploy/api")
    assert pending["status"] == "pending_human"

    approved = ops.evaluate_ops_command(env="prod", command="kubectl rollout restart deploy/api", oncall_approved=True)
    assert approved["status"] == "done"


def test_secrets_are_scrubbed_from_output():
    res = ops.evaluate_ops_command(
        env="staging",
        command="kubectl logs deploy/api",
        raw_output="api_key=supersecret token=abc12345 key=sk-1234567890abcdef",
    )
    assert res["status"] == "done"
    assert "supersecret" not in res["public_reply"]
    assert "abc12345" not in res["public_reply"]
    assert "sk-1234567890abcdef" not in res["public_reply"]
    assert "[已脱敏]" in res["public_reply"]
    assert "[KEY已脱敏]" in res["public_reply"]
