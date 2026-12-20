"""覆盖全部 9 个业务领域插件的正常放行、风险拦截、人工确认与输出脱敏。"""

from __future__ import annotations

from tutorial.domain_cases import ALL_PLUGINS, SAMPLE_PAYLOADS, run_domain
from tutorial.domain_cases.registry import main


def test_all_9_plugins_registered():
    assert len(ALL_PLUGINS) == 9
    assert set(ALL_PLUGINS) == set(SAMPLE_PAYLOADS)


def test_all_9_samples_pass_and_redact_internal_fields():
    for key, plugin in ALL_PLUGINS.items():
        res = run_domain(plugin, SAMPLE_PAYLOADS[key])
        assert res.status == "done", key
        assert res.redacted_fields, f"{key} should redact internal fields"
        for hidden in res.redacted_fields:
            assert hidden in res.internal_trace, f"{key} missing trace field {hidden}"


def test_customer_service_gate():
    p = ALL_PLUGINS["customer-service"]
    assert run_domain(p, {"order_id": "O1", "refund_cents": -1}).status == "blocked"
    assert run_domain(p, {"order_id": "O1", "refund_cents": 80000}).status == "pending_human"
    assert run_domain(p, {"order_id": "O1", "refund_cents": 80000}, human_approved=True).status == "done"


def test_sales_crm_gate():
    p = ALL_PLUGINS["sales-crm"]
    assert run_domain(p, {"customer": "C", "list_price": 1000, "discount_rate": 0.5}).status == "blocked"
    assert run_domain(p, {"customer": "C", "list_price": 1000, "batch_size": 500}).status == "pending_human"


def test_devops_it_gate():
    p = ALL_PLUGINS["devops-it"]
    assert run_domain(p, {"env": "staging", "command": "rm -rf /"}).status == "blocked"
    assert run_domain(p, {"env": "prod", "command": "kubectl rollout restart"}).status == "pending_human"
    res = run_domain(p, SAMPLE_PAYLOADS["devops-it"])
    assert "ops-secret-token" not in res.public_reply


def test_finance_audit_gate():
    p = ALL_PLUGINS["finance-audit"]
    bad = {"rows": [{"invoice_id": "F1", "kind": "detail", "cents": 100}, {"invoice_id": "F1", "kind": "detail", "cents": 200}]}
    assert run_domain(p, bad).status == "blocked"
    res = run_domain(p, SAMPLE_PAYLOADS["finance-audit"])
    assert "2 张发票" in res.public_reply and "21.00 元" in res.public_reply


def test_legal_compliance_gate():
    p = ALL_PLUGINS["legal-compliance"]
    old_law = {**SAMPLE_PAYLOADS["legal-compliance"], "opinion": "根据《合同法》规定"}
    assert run_domain(p, old_law).status == "blocked"
    bad_quote = {**SAMPLE_PAYLOADS["legal-compliance"], "quote": "不存在的条文"}
    assert run_domain(p, bad_quote).status == "blocked"


def test_hr_gate():
    p = ALL_PLUGINS["hr"]
    assert run_domain(p, {"candidate": "甲", "criteria": "仅限男性", "policy_version": "2026-v1"}).status == "blocked"
    assert run_domain(p, {"candidate": "甲", "criteria": "3年经验"}).status == "blocked"
    res = run_domain(p, SAMPLE_PAYLOADS["hr"])
    assert "13800000000" not in res.public_reply


def test_procurement_gate():
    p = ALL_PLUGINS["procurement"]
    assert run_domain(p, {"vendor": "V", "qty": 0, "unit_price": 100}).status == "blocked"
    assert run_domain(p, {"vendor": "V", "qty": 200, "unit_price": 1000}).status == "pending_human"


def test_healthcare_gov_gate():
    p = ALL_PLUGINS["healthcare-gov"]
    assert run_domain(p, {"sql": "DROP TABLE claims"}).status == "blocked"
    assert run_domain(p, {"sql": "SELECT * FROM claims WHERE kind = 'summary'"}).status == "blocked"
    assert run_domain(p, {"sql": "SELECT * FROM claims WHERE kind = 'detail'", "claim_violation": True}).status == "pending_human"
    res = run_domain(p, SAMPLE_PAYLOADS["healthcare-gov"])
    assert "3 笔明细" in res.public_reply and "32.20 元" in res.public_reply
    assert "SELECT" not in res.public_reply


def test_ecommerce_content_gate():
    p = ALL_PLUGINS["ecommerce-content"]
    assert run_domain(p, {"sku": "S1", "copy": "全网第一好用"}).status == "blocked"
    res = run_domain(p, SAMPLE_PAYLOADS["ecommerce-content"])
    assert "0.42" not in res.public_reply


def test_cli_runs_all_and_rejects_unknown(capsys):
    assert main(["all"]) == 0
    out = capsys.readouterr().out
    assert "[customer-service]" in out and "[ecommerce-content]" in out
    assert main(["no-such-domain"]) == 1
