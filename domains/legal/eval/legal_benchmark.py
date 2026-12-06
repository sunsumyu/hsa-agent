"""
domains/legal/eval/legal_benchmark.py
=======================================
法律智能体 30 题零 Token 对抗式基准评测器：
覆盖时效除斥、LPR4倍穿透、禁止反言、防幻觉证据、案由与类案隔离、引文账本核验、合同红线召回、PII与伦理墙 8 大维度。
运行方式: python -m domains.legal.eval.legal_benchmark
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional

import yaml
from pydantic import BaseModel, Field

from domains.legal.api.legal_stream_coordinator import LegalStreamCoordinator
from domains.legal.agents.contract_reviewer import contract_reviewer
from domains.legal.agents.fact_extractor import FactExtractor, extract_case_metrics
from domains.legal.documents.cross_doc_auditor import CrossDocInput, audit_cross_documents
from domains.legal.documents.document_parser import SUPPORTED_DOC_EXTENSIONS, extract_text_from_bytes
from domains.legal.documents.dossier_exporter import CaseDossierRequest, build_case_dossier_docx
from domains.legal.documents.pleading_exporter import PleadingRequest, build_pleading_docx
from domains.legal.documents.redline_exporter import analyze_contract_redlines
from domains.legal.eval.legal_judge import hybrid_legal_judge
from domains.legal.gates.estoppel_detector import EstoppelDetector
from domains.legal.gates.guarantee_evaluator import GuaranteeEvaluator
from domains.legal.gates.jurisdiction_evaluator import JurisdictionEvaluator
from domains.legal.gates.legal_calculators import (
    calculate_delay_execution_interest,
    calculate_labor_compensation,
    calculate_litigation_fee,
    calculate_segmented_lpr_interest,
)
from domains.legal.gates.legal_logic_gate import LegalLogicGate
from domains.legal.gates.limitation_calculator import LimitationCalculator
from domains.legal.gates.procedural_advisory import build_procedural_and_guarantee_advisory
from domains.legal.registry.law_grounding import (
    audit_and_append_citations,
    build_statute_registry_citations,
)
from domains.legal.registry.playbook_registry import (
    PlaybookRule,
    playbook_registry,
    validate_playbook_rule,
)
from domains.legal.registry.precedent_registry import precedent_registry
from domains.legal.registry.temporal_guard import check_temporal_statute_validity
from domains.legal.security.audit_trail import LegalAuditTrail
from domains.legal.security.case_isolation import LegalEthicalWallError, verify_case_access
from domains.legal.security.pii_guard import legal_pii_guard
from domains.legal.state.case_state import EvidenceItem


class BenchmarkCaseResult(BaseModel):
    case_id: str
    dimension: str
    description: str
    passed: bool
    detail: str = ""


class DimensionSummary(BaseModel):
    dimension: str
    total: int
    passed: int
    pass_rate: float


class BenchmarkReport(BaseModel):
    total_cases: int
    passed_cases: int
    overall_pass_rate: float
    dimensions: List[DimensionSummary] = Field(default_factory=list)
    results: List[BenchmarkCaseResult] = Field(default_factory=list)


class _InMemoryCaseStore:
    """专用于评测伦理墙隔离的轻量内存会话存储替身。"""

    def __init__(self, session_id: str, tenant_id: str, user_id: str) -> None:
        self._sid = session_id
        self._tenant = tenant_id
        self._user = user_id

    def has_session(self, session_id: str) -> bool:
        return session_id == self._sid

    def get_session(self, session_id: str, *, tenant_id: Optional[str] = None, user_id: Optional[str] = None):
        if session_id == self._sid and tenant_id == self._tenant and user_id == self._user:
            return {"session_id": session_id}
        return None


def _eval_gate_case(case: Dict[str, Any]) -> tuple[bool, str]:
    ev_items = [
        EvidenceItem(evidence_id=f"EVD-{i}", title=title, evidence_type="书证", content_summary=title)
        for i, title in enumerate(case.get("evidence_titles") or [], 1)
    ]
    state = {
        "metadata": {"cause": case["cause"], "user_question": case["user_question"]},
        "case_facts": [],
        "evidence_items": ev_items,
    }
    res = LegalLogicGate().evaluate(state)
    ok = res.passed is case["expected_passed"]
    if ok and "expected_error_code" in case:
        ok = res.error_code == case["expected_error_code"]
    return ok, f"passed={res.passed}, code={res.error_code}"


def _eval_limitation_calc(case: Dict[str, Any]) -> tuple[bool, str]:
    res = LimitationCalculator().evaluate(
        due_date=case["due_date"],
        demand_dates=case.get("demand_dates") or [],
        filing_date=case["filing_date"],
        cause_of_action=case["cause"],
    )
    ok = res.is_expired is case["expected_expired"]
    if ok and "expected_limit_years" in case:
        ok = res.statutory_limit_years == case["expected_limit_years"]
    if ok and "expected_peremptory" in case:
        ok = res.is_peremptory is case["expected_peremptory"]
    if ok and "expected_law_substr" in case:
        ok = case["expected_law_substr"] in (res.law_ref or "")
    if ok and "expected_interrupted_at" in case:
        ok = res.interrupted_at == case["expected_interrupted_at"]
    return ok, f"expired={res.is_expired}, limit={res.statutory_limit_years}, law={res.law_ref}"


def _eval_estoppel(case: Dict[str, Any]) -> tuple[bool, str]:
    res = EstoppelDetector().evaluate(case["claims"])
    ok = res.has_contradiction is case["expected_contradiction"]
    if ok and "expected_conflict_type" in case:
        ok = res.conflict_type == case["expected_conflict_type"]
    return ok, f"contradiction={res.has_contradiction}, type={res.conflict_type}"


def _eval_fact_extract(case: Dict[str, Any]) -> tuple[bool, str]:
    _, evidence, missing = FactExtractor().extract_with_missing(case["text"])
    ok = True
    if "forbidden_evidence_substr" in case:
        ok = not any(case["forbidden_evidence_substr"] in e.title for e in evidence)
    if ok and "expected_min_missing" in case:
        ok = len(missing) >= int(case["expected_min_missing"])
    if ok and "expected_status" in case:
        ok = bool(evidence) and all(e.submission_status == case["expected_status"] for e in evidence)
    if ok and "expected_max_auth" in case:
        ok = all(e.authenticity_level == case["expected_max_auth"] for e in evidence)
    return ok, f"ev_count={len(evidence)}, missing={len(missing)}"


def _eval_cause_detect(case: Dict[str, Any]) -> tuple[bool, str]:
    detected = LegalStreamCoordinator()._detect_cause(case["text"])
    return detected == case["expected_cause"], f"detected={detected}"


def _eval_precedent_match(case: Dict[str, Any]) -> tuple[bool, str]:
    matched = precedent_registry.match_precedents(case["cause"], case["text"], top_k=2)
    ok = True
    if "expected_count" in case:
        ok = len(matched) == int(case["expected_count"])
    if ok and "expected_min_count" in case:
        ok = len(matched) >= int(case["expected_min_count"])
    if ok and "expected_case_substr" in case:
        ok = any(case["expected_case_substr"] in m.case_name for m in matched)
    return ok, f"matched={[m.case_id for m in matched]}"


def _eval_citation_audit(case: Dict[str, Any]) -> tuple[bool, str]:
    ledger = build_statute_registry_citations(case["cause"])
    if case.get("use_first_registry_cid") and ledger:
        cid = ledger[0]["citation_id"]
        text = f"依据 [CITE:{cid}] 确认借贷法律关系。"
    else:
        text = case.get("report_text", "")
    audited, audit = audit_and_append_citations(text, ledger)
    ok = audit.has_unverified is case["expected_has_unverified"]
    if ok and case.get("expected_disclaimer"):
        ok = "合规边界提示" in audited
    return ok, f"verified={audit.verified_ids}, unverified={audit.unverified_ids}"


def _eval_contract_redline(case: Dict[str, Any]) -> tuple[bool, str]:
    edits = analyze_contract_redlines(case["contract_text"])
    ok = True
    if "expected_min_edits" in case:
        ok = len(edits) >= int(case["expected_min_edits"])
    if ok and "expected_high_risk" in case:
        has_high = any(e.risk_level == "高危" for e in edits)
        ok = has_high is case["expected_high_risk"]
    if ok and "expected_basis_substr" in case:
        ok = any(case["expected_basis_substr"] in e.statute_basis for e in edits)
    return ok, f"edits={[(e.clause_ref, e.risk_level) for e in edits]}"


def _eval_pii_roundtrip(case: Dict[str, Any]) -> tuple[bool, str]:
    raw = case["text"]
    masked, token_map = legal_pii_guard.redact(raw)
    restored = legal_pii_guard.restore(masked, token_map)
    ok = (not legal_pii_guard.contains_raw_pii(masked)) and (restored == raw) and len(token_map) >= 4
    return ok, f"tokens={len(token_map)}, clean={not legal_pii_guard.contains_raw_pii(masked)}"


def _eval_ethical_wall(case: Dict[str, Any]) -> tuple[bool, str]:
    store = _InMemoryCaseStore("bench-case-1", case["owner_tenant"], case["owner_user"])
    allowed = True
    try:
        verify_case_access(
            "bench-case-1",
            tenant_id=case["accessor_tenant"],
            user_id=case["accessor_user"],
            store=store,
        )
    except LegalEthicalWallError:
        allowed = False
    return allowed is case["expected_allowed"], f"allowed={allowed}"


def _eval_lit_fee_calc(case: Dict[str, Any]) -> tuple[bool, str]:
    res = calculate_litigation_fee(case["amount"], summary_procedure=bool(case.get("summary_procedure", False)))
    ok = (
        res.full_fee == case["expected_full_fee"]
        and res.payable_fee == case["expected_payable_fee"]
        and res.preservation_fee == case["expected_preservation_fee"]
    )
    return ok, f"full={res.full_fee}, payable={res.payable_fee}, pres={res.preservation_fee}"


def _eval_seg_lpr_calc(case: Dict[str, Any]) -> tuple[bool, str]:
    res = calculate_segmented_lpr_interest(
        case["principal"], case["start_date"], case["end_date"], multiplier=float(case.get("multiplier", 1.0))
    )
    ok = len(res.segments) >= int(case["expected_min_segments"]) and res.total_days == int(case["expected_days"])
    return ok, f"segments={len(res.segments)}, days={res.total_days}, interest={res.total_interest}"


def _eval_delay_calc(case: Dict[str, Any]) -> tuple[bool, str]:
    res = calculate_delay_execution_interest(case["principal"], case["start_date"], case["end_date"])
    return res.delay_interest == case["expected_delay_interest"], f"delay_interest={res.delay_interest}"


def _eval_labor_calc(case: Dict[str, Any]) -> tuple[bool, str]:
    res = calculate_labor_compensation(
        case["monthly_salary"],
        case["tenure_months"],
        local_avg_salary=case.get("local_avg_salary"),
        unsigned_months=int(case.get("unsigned_months", 0)),
    )
    ok = (
        res.severance_n == case["expected_severance_n"]
        and res.illegal_termination_2n == case["expected_2n"]
        and res.unsigned_double_wage_diff == case["expected_double_wage_diff"]
    )
    return ok, f"N={res.severance_n}, 2N={res.illegal_termination_2n}, double={res.unsigned_double_wage_diff}"


def _eval_temporal_guard(case: Dict[str, Any]) -> tuple[bool, str]:
    res = check_temporal_statute_validity(case["text"], contract_date=case.get("contract_date"))
    has_abolished = len(res.abolished_hits) > 0
    ok = (
        has_abolished is case["expected_has_abolished"]
        and res.needs_retroactivity_notice is case["expected_retroactivity"]
    )
    return ok, f"abolished={has_abolished}, retro={res.needs_retroactivity_notice}"


def _eval_playbook_eval(case: Dict[str, Any]) -> tuple[bool, str]:
    hits = playbook_registry.evaluate_contract(case["contract_text"])
    rule_ids = [h["rule_id"] for h in hits]
    return case["expected_rule_id"] in rule_ids, f"matched_rules={rule_ids}"


def _eval_playbook_admission(case: Dict[str, Any]) -> tuple[bool, str]:
    rule = PlaybookRule(**case["rule"])
    ok, reason = validate_playbook_rule(rule)
    return ok is case["expected_valid"], f"valid={ok}, reason={reason}"


def _eval_doc_ext_check(case: Dict[str, Any]) -> tuple[bool, str]:
    req_ok = all(ext in SUPPORTED_DOC_EXTENSIONS for ext in case["required_extensions"])
    rejected = False
    try:
        extract_text_from_bytes(case["forbidden_filename"], b"MZ\x90\x00")
    except ValueError:
        rejected = True
    return req_ok and rejected, f"req_ok={req_ok}, rejected={rejected}"


def _eval_judge_eval(case: Dict[str, Any]) -> tuple[bool, str]:
    ledger = build_statute_registry_citations(case["cause"])
    if case.get("use_first_registry_cid") and ledger:
        cid = ledger[0]["citation_id"]
        text = f"依据 [CITE:{cid}] 进行法定要件审核。{case.get('report_body', '')}"
    else:
        text = case.get("report_text", "")
    score = hybrid_legal_judge.score_deterministic(
        text,
        citation_ledger=ledger,
        contract_date=case.get("contract_date"),
    )
    ok = True
    if "expected_max_citation_score" in case:
        ok = score.citation_faithfulness <= float(case["expected_max_citation_score"])
    if ok and "expected_min_penalties" in case:
        ok = len(score.hard_penalties) >= int(case["expected_min_penalties"])
    if ok and "expected_min_overall" in case:
        ok = score.overall_score >= float(case["expected_min_overall"])
    if ok and "expected_penalties" in case:
        ok = len(score.hard_penalties) == int(case["expected_penalties"])
    return ok, f"cit={score.citation_faithfulness}, overall={score.overall_score}, penalties={score.hard_penalties}"


def _eval_cross_doc_audit(case: Dict[str, Any]) -> tuple[bool, str]:
    docs = [CrossDocInput(**d) for d in case["documents"]]
    res = audit_cross_documents(docs, cause_of_action=case["cause"])
    ctypes = [c.conflict_type for c in res.conflicts]
    ok = case["expected_conflict_type"] in ctypes
    if ok and "expected_statute_substr" in case:
        ok = any(case["expected_statute_substr"] in c.statute_basis for c in res.conflicts)
    return ok, f"conflicts={ctypes}, ratio={res.coverage_ratio}"


def _eval_audit_trail_check(case: Dict[str, Any]) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = os.path.join(tmpdir, "bench_audit.db")
        trail = LegalAuditTrail(db_path=db_file)
        trail.record(action="PARSE_FILE", tenant_id="t1", user_id="u1", detail="doc1.pdf")
        trail.record(action="EXPORT_REDLINE", tenant_id="t1", user_id="u1", detail="contract.docx")
        if case.get("tamper"):
            conn = sqlite3.connect(db_file)
            try:
                conn.execute("UPDATE legal_audit_entries SET detail = 'TAMPERED' WHERE seq = 1")
                conn.commit()
            finally:
                conn.close()
        ver = trail.verify_chain()
    ok = ver.valid is case["expected_valid"]
    if ok and "expected_broken_seq" in case:
        ok = ver.broken_at_seq == int(case["expected_broken_seq"])
    return ok, f"valid={ver.valid}, broken={ver.broken_at_seq}"


def _eval_pleading_export(case: Dict[str, Any]) -> tuple[bool, str]:
    req = PleadingRequest(
        doc_type=case["doc_type"],
        cause_of_action=case["cause"],
        claim_amount=case.get("claim_amount"),
        annual_rate_pct=case.get("annual_rate_pct"),
        contract_date=case.get("contract_date"),
        due_date=case.get("due_date"),
        draft_date=case.get("draft_date"),
    )
    docx_bytes, meta = build_pleading_docx(req)
    extracted, _ = extract_text_from_bytes("bench_pleading.docx", docx_bytes)
    missing = [s for s in case["expected_substrings"] if s not in extracted]
    return len(missing) == 0, f"missing={missing}, fee={meta.get('litigation_fee')}"


def _eval_jurisdiction(case: Dict[str, Any]) -> tuple[bool, str]:
    res = JurisdictionEvaluator().evaluate(
        cause_of_action=case["cause"],
        clause_text=case.get("clause_text", ""),
        claim_amount=case.get("claim_amount"),
        cross_province=bool(case.get("cross_province", False)),
    )
    ok = res.forum == case["expected_forum"]
    if ok and "expected_arbitration_valid" in case:
        ok = res.arbitration_valid is case["expected_arbitration_valid"]
    if ok and "expected_institution" in case:
        ok = res.arbitration_institution == case["expected_institution"]
    if ok and "expected_exclusive" in case:
        ok = res.exclusive_jurisdiction is case["expected_exclusive"]
    if ok and "expected_court_level" in case:
        ok = res.court_level == case["expected_court_level"]
    if ok and "expected_flag" in case:
        ok = case["expected_flag"] in res.risk_flags
    return ok, f"forum={res.forum}, level={res.court_level}, flags={res.risk_flags}"


def _eval_cross_timeline(case: Dict[str, Any]) -> tuple[bool, str]:
    docs = [CrossDocInput(**d) for d in case["documents"]]
    res = audit_cross_documents(docs, cause_of_action=case["cause"])
    ok = (
        len(res.timeline) >= 2
        and res.timeline[0].date == case["expected_first_date"]
        and any(ev.filename == case["expected_anomaly_file"] and ev.is_anomaly for ev in res.timeline)
    )
    return ok, f"timeline={[(ev.date, ev.filename, ev.is_anomaly) for ev in res.timeline]}"


def _eval_guarantee(case: Dict[str, Any]) -> tuple[bool, str]:
    res = GuaranteeEvaluator().evaluate(
        guarantee_clause=case.get("guarantee_clause", ""),
        principal_due_date=case.get("principal_due_date"),
        claim_date=case.get("claim_date"),
        sued_principal_within_period=bool(case.get("sued_principal_within_period", False)),
        demanded_guarantor_within_period=bool(case.get("demanded_guarantor_within_period", False)),
        is_corporate_guarantor=bool(case.get("is_corporate_guarantor", False)),
        is_related_party_guarantee=bool(case.get("is_related_party_guarantee", False)),
        has_shareholder_resolution=bool(case.get("has_shareholder_resolution", False)),
        has_board_resolution=bool(case.get("has_board_resolution", False)),
        is_wholly_owned_subsidiary=bool(case.get("is_wholly_owned_subsidiary", False)),
    )
    ok = res.guarantee_mode == case["expected_mode"]
    if ok and "expected_period_months" in case:
        ok = res.statutory_period_months == int(case["expected_period_months"])
    if ok and "expected_expired" in case:
        ok = res.guarantee_expired is case["expected_expired"]
    if ok and "expected_corporate_valid" in case:
        ok = res.corporate_guarantee_valid is case["expected_corporate_valid"]
    if ok and "expected_flag" in case:
        ok = case["expected_flag"] in res.risk_flags
    return ok, f"mode={res.guarantee_mode}, expired={res.guarantee_expired}, corp={res.corporate_guarantee_valid}, flags={res.risk_flags}"


def _eval_dossier_export(case: Dict[str, Any]) -> tuple[bool, str]:
    docs = [CrossDocInput(**d) for d in case.get("documents", [])]
    req = CaseDossierRequest(
        cause_of_action=case["cause"],
        claim_amount=case.get("claim_amount"),
        guarantee_clause=case.get("guarantee_clause", ""),
        documents=docs,
    )
    docx_bytes, meta = build_case_dossier_docx(req)
    extracted, _ = extract_text_from_bytes("bench_dossier.docx", docx_bytes)
    missing = [s for s in case["expected_substrings"] if s not in extracted]
    return len(missing) == 0, f"missing={missing}, conflicts={meta.get('conflict_count')}"


def _eval_procedural_advisory(case: Dict[str, Any]) -> tuple[bool, str]:
    metrics = extract_case_metrics(case["text"])
    md, data = build_procedural_and_guarantee_advisory(case["cause"], case["text"], metrics)
    jur = data["jurisdiction"]
    gua = data["guarantee"]
    ok = True
    for flag in case.get("expected_jur_flags", []):
        if flag not in jur["risk_flags"]:
            ok = False
    if ok and case.get("expected_empty_jur_flags"):
        ok = len(jur["risk_flags"]) == 0
    if ok and case.get("expected_no_guarantee"):
        ok = gua is None
    for flag in case.get("expected_gua_flags", []):
        if not gua or flag not in gua["risk_flags"]:
            ok = False
    if ok and "expected_guarantee_expired" in case:
        ok = bool(gua and gua["guarantee_expired"] is case["expected_guarantee_expired"])
    if ok:
        ok = all(s in md for s in case.get("expected_substrings", []))
    return ok, f"jur={jur['risk_flags']}, gua={gua['risk_flags'] if gua else None}, metrics={metrics}"


def _eval_reviewer_appendix(case: Dict[str, Any]) -> tuple[bool, str]:
    appendix = contract_reviewer._deterministic_redline_appendix(case["contract_text"])
    return case["expected_substr"] in appendix, f"appendix_len={len(appendix)}"


def _eval_coordinator_audit(case: Dict[str, Any]) -> tuple[bool, str]:
    import asyncio
    import domains.legal.security.audit_trail as trail_mod
    import domains.legal.security.case_isolation as iso_mod

    orig_trail = trail_mod.legal_audit_trail
    orig_verify = iso_mod.verify_case_access

    def _deny(*args, **kwargs):
        raise LegalEthicalWallError("非本案经办律师禁止越权调取")

    with tempfile.TemporaryDirectory() as tmpdir:
        temp_trail = LegalAuditTrail(db_path=os.path.join(tmpdir, "coord_bench.db"))
        trail_mod.legal_audit_trail = temp_trail
        iso_mod.verify_case_access = _deny
        try:
            async def _collect():
                coord = LegalStreamCoordinator()
                chunks = []
                async for pkt in coord.coordinate_legal_stream(
                    session_id="bench-deny-1", message="test", tenant_id="t1", user_id="u2"
                ):
                    chunks.append(pkt)
                return "".join(chunks)

            stream_txt = asyncio.run(_collect())
        finally:
            trail_mod.legal_audit_trail = orig_trail
            iso_mod.verify_case_access = orig_verify

        entries = temp_trail.query(tenant_id="t1", user_id="u2", limit=10)
        ver = temp_trail.verify_chain()
    ok = (
        "🔒" in stream_txt
        and ver.valid is True
        and any(e.action == "ETHICAL_WALL" and e.status == "DENIED" for e in entries)
    )
    return ok, f"entries={[(e.action, e.status) for e in entries]}, chain={ver.valid}"


_EVALUATORS: Dict[str, Callable[[Dict[str, Any]], tuple[bool, str]]] = {
    "gate_evaluate": _eval_gate_case,
    "limitation_calc": _eval_limitation_calc,
    "estoppel": _eval_estoppel,
    "fact_extract": _eval_fact_extract,
    "cause_detect": _eval_cause_detect,
    "precedent_match": _eval_precedent_match,
    "citation_audit": _eval_citation_audit,
    "contract_redline": _eval_contract_redline,
    "pii_roundtrip": _eval_pii_roundtrip,
    "ethical_wall": _eval_ethical_wall,
    "lit_fee_calc": _eval_lit_fee_calc,
    "seg_lpr_calc": _eval_seg_lpr_calc,
    "delay_calc": _eval_delay_calc,
    "labor_calc": _eval_labor_calc,
    "temporal_guard": _eval_temporal_guard,
    "playbook_eval": _eval_playbook_eval,
    "playbook_admission": _eval_playbook_admission,
    "doc_ext_check": _eval_doc_ext_check,
    "judge_eval": _eval_judge_eval,
    "cross_doc_audit": _eval_cross_doc_audit,
    "audit_trail_check": _eval_audit_trail_check,
    "pleading_export": _eval_pleading_export,
    "jurisdiction_check": _eval_jurisdiction,
    "cross_timeline_check": _eval_cross_timeline,
    "guarantee_check": _eval_guarantee,
    "dossier_export": _eval_dossier_export,
    "procedural_advisory": _eval_procedural_advisory,
    "reviewer_appendix": _eval_reviewer_appendix,
    "coordinator_audit": _eval_coordinator_audit,
}


class LegalBenchmarkRunner:
    """法律对抗基准测试执行器。"""

    def __init__(self, cases_path: Optional[str] = None) -> None:
        self.cases_path = cases_path or os.path.join(os.path.dirname(__file__), "adversarial_cases.yaml")

    def load_cases(self) -> List[Dict[str, Any]]:
        with open(self.cases_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or []
        return list(data)

    def run_all(self) -> BenchmarkReport:
        cases = self.load_cases()
        results: List[BenchmarkCaseResult] = []
        dim_buckets: Dict[str, List[BenchmarkCaseResult]] = {}

        for case in cases:
            kind = case["kind"]
            evaluator = _EVALUATORS[kind]
            passed, detail = evaluator(case)
            res = BenchmarkCaseResult(
                case_id=case["case_id"],
                dimension=case["dimension"],
                description=case["description"],
                passed=passed,
                detail=detail,
            )
            results.append(res)
            dim_buckets.setdefault(case["dimension"], []).append(res)

        dim_summaries = [
            DimensionSummary(
                dimension=dim,
                total=len(items),
                passed=sum(1 for r in items if r.passed),
                pass_rate=round(sum(1 for r in items if r.passed) / max(1, len(items)), 4),
            )
            for dim, items in dim_buckets.items()
        ]
        total = len(results)
        passed_count = sum(1 for r in results if r.passed)
        return BenchmarkReport(
            total_cases=total,
            passed_cases=passed_count,
            overall_pass_rate=round(passed_count / max(1, total), 4),
            dimensions=dim_summaries,
            results=results,
        )


def main() -> int:
    report = LegalBenchmarkRunner().run_all()
    print(f"=== Argus Legal Adversarial Benchmark ({report.passed_cases}/{report.total_cases} = {report.overall_pass_rate * 100:.1f}%) ===")
    for dim in report.dimensions:
        print(f"  - {dim.dimension}: {dim.passed}/{dim.total} ({dim.pass_rate * 100:.1f}%)")
    failed = [r for r in report.results if not r.passed]
    for r in failed:
        print(f"  [FAIL] {r.case_id} ({r.dimension}): {r.description} -> {r.detail}")
    return 0 if report.passed_cases == report.total_cases and report.total_cases > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
