# -*- coding: utf-8 -*-
"""tests/unit/core/test_parallel_gate.py: 并行门禁调度器单测（零 LLM）。"""
from pathlib import Path

from scripts.run_parallel_gate import (
    acquire_gate_lock,
    build_capped_env,
    resolve_impacted_tests,
)


def test_resolve_impacted_tests_maps_changed_modules() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    targets = resolve_impacted_tests(
        [
            "app/api/egress/policy.py",
            "domains/legal/eval/legal_benchmark.py",
            "tests/unit/core/test_parallel_gate.py",
        ],
        repo_root=repo_root,
    )
    assert "tests/unit/egress" in targets
    assert "tests/unit/legal" in targets
    assert "tests/unit/core/test_parallel_gate.py" in targets


def test_resolve_impacted_tests_falls_back_to_egress_guard() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    targets = resolve_impacted_tests(["README.md"], repo_root=repo_root)
    assert targets == ["tests/unit/egress"]


def test_build_capped_env_limits_thread_vars() -> None:
    env = build_capped_env(max_threads=3)
    assert env["OMP_NUM_THREADS"] == "3"
    assert env["OPENBLAS_NUM_THREADS"] == "3"
    assert env["MKL_NUM_THREADS"] == "3"


def test_acquire_gate_lock_creates_and_releases(tmp_path: Path) -> None:
    lock_file = tmp_path / "gate.lock"
    with acquire_gate_lock(lock_file):
        assert lock_file.exists()
