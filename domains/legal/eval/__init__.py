"""
domains/legal/eval/__init__.py
==============================
法律智能体对抗式评测基准包。
"""

__all__ = [
    "BenchmarkCaseResult",
    "BenchmarkReport",
    "DimensionSummary",
    "HybridLegalJudge",
    "LegalBenchmarkRunner",
    "LegalJudgeScore",
    "hybrid_legal_judge",
]


def __getattr__(name: str):
    if name in {"BenchmarkCaseResult", "BenchmarkReport", "DimensionSummary", "LegalBenchmarkRunner"}:
        from domains.legal.eval import legal_benchmark

        return getattr(legal_benchmark, name)
    if name in {"HybridLegalJudge", "LegalJudgeScore", "hybrid_legal_judge"}:
        from domains.legal.eval import legal_judge

        return getattr(legal_judge, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
