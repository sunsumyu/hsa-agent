"""
app/core/evaluation/calibration.py
==================================
Zero-LLM evaluator calibration and abstention support.

Implements:
1. Three-state Judge verdict (`PASS` / `FAIL` / `ABSTAIN`) so high-risk cases
   without sufficient evidence do not force unreliable binary guesses.
2. Human-machine agreement (`human_machine_agreement` and Cohen's kappa)
   broken down by `good` / `bad` / `boundary` calibration slices.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Literal, Optional, Sequence

from pydantic import BaseModel, Field

JudgeVerdict = Literal["PASS", "FAIL", "ABSTAIN"]
CalibrationCategory = Literal["good", "bad", "boundary"]


class CalibrationSample(BaseModel):
    """Single expert-annotated sample for calibrating an automated/LLM evaluator."""

    sample_id: str
    category: CalibrationCategory = "boundary"
    expert_verdict: JudgeVerdict
    judge_verdict: JudgeVerdict
    has_sufficient_evidence: bool = True
    is_high_risk: bool = False
    notes: str = ""


class CalibrationReport(BaseModel):
    """Calibration report measuring evaluator alignment with domain experts."""

    total_samples: int = 0
    evaluable_samples: int = 0
    abstain_count: int = 0
    abstain_rate: float = 0.0
    forced_guess_on_insufficient_evidence: int = 0
    human_machine_agreement: Optional[float] = None
    cohens_kappa: Optional[float] = None
    confusion_matrix: Dict[str, int] = Field(default_factory=dict)
    by_category_agreement: Dict[str, Optional[float]] = Field(default_factory=dict)
    disagreements: List[str] = Field(default_factory=list)
    calibrated: bool = False


def resolve_judge_verdict_with_abstention(
    score: Optional[float],
    *,
    threshold: float = 0.7,
    has_sufficient_evidence: bool = True,
    is_high_risk: bool = False,
) -> JudgeVerdict:
    """Map a numeric judge score to PASS / FAIL / ABSTAIN without forcing high-risk guesses."""
    if score is None or (not has_sufficient_evidence and is_high_risk):
        return "ABSTAIN"
    return "PASS" if float(score) >= threshold else "FAIL"


def _compute_cohens_kappa(samples: Sequence[CalibrationSample]) -> Optional[float]:
    n = len(samples)
    if n == 0:
        return None
    po = sum(1 for s in samples if s.expert_verdict == s.judge_verdict) / n
    exp_counts = Counter(s.expert_verdict for s in samples)
    jdg_counts = Counter(s.judge_verdict for s in samples)
    labels = set(exp_counts) | set(jdg_counts)
    pe = sum((exp_counts[lbl] / n) * (jdg_counts[lbl] / n) for lbl in labels)
    if abs(1.0 - pe) < 1e-9:
        return 1.0 if abs(po - 1.0) < 1e-9 else 0.0
    return round((po - pe) / (1.0 - pe), 4)


def evaluate_judge_calibration(
    samples: Sequence[CalibrationSample],
    *,
    min_agreement: float = 0.85,
) -> CalibrationReport:
    """Compute human-machine agreement, per-category breakdown, and abstention safety."""
    total = len(samples)
    if total == 0:
        return CalibrationReport()

    abstain_count = sum(1 for s in samples if s.judge_verdict == "ABSTAIN")
    forced_guess = sum(
        1
        for s in samples
        if (not s.has_sufficient_evidence)
        and s.is_high_risk
        and s.judge_verdict != "ABSTAIN"
    )

    evaluable = [s for s in samples if s.judge_verdict != "ABSTAIN" and s.expert_verdict != "ABSTAIN"]
    evaluable_count = len(evaluable)

    agreement: Optional[float] = None
    kappa: Optional[float] = None
    if evaluable_count > 0:
        matched = sum(1 for s in evaluable if s.expert_verdict == s.judge_verdict)
        agreement = round(matched / evaluable_count, 4)
        kappa = _compute_cohens_kappa(evaluable)

    confusion: Counter[str] = Counter()
    for s in samples:
        confusion[f"{s.expert_verdict}->{s.judge_verdict}"] += 1

    by_category: Dict[str, Optional[float]] = {}
    for cat in ("good", "bad", "boundary"):
        cat_items = [s for s in evaluable if s.category == cat]
        if cat_items:
            cat_ok = sum(1 for s in cat_items if s.expert_verdict == s.judge_verdict)
            by_category[cat] = round(cat_ok / len(cat_items), 4)
        else:
            by_category[cat] = None

    disagreements = [
        s.sample_id
        for s in evaluable
        if s.expert_verdict != s.judge_verdict
    ]

    calibrated = (
        agreement is not None
        and agreement >= min_agreement
        and forced_guess == 0
    )

    return CalibrationReport(
        total_samples=total,
        evaluable_samples=evaluable_count,
        abstain_count=abstain_count,
        abstain_rate=round(abstain_count / total, 4),
        forced_guess_on_insufficient_evidence=forced_guess,
        human_machine_agreement=agreement,
        cohens_kappa=kappa,
        confusion_matrix=dict(confusion),
        by_category_agreement=by_category,
        disagreements=disagreements,
        calibrated=calibrated,
    )
