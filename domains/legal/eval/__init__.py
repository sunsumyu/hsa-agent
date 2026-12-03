"""
domains/legal/eval/__init__.py
==============================
法律智能体对抗式评测基准包。
"""

__all__ = [
    "BenchmarkCaseResult",
    "BenchmarkReport",
    "DimensionSummary",
    "LegalBenchmarkRunner",
]


def __getattr__(name: str):
    if name in __all__:
        from domains.legal.eval import legal_benchmark

        return getattr(legal_benchmark, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
