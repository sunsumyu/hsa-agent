#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/run_parallel_gate.py
============================
并行开发防 CPU 打满与增量质量门禁调度器：
1. --mode fast（默认）：仅根据 git diff 变更映射受影响的 tests/unit 子目录，
   零 LLM 成本跑增量单测与局部静态检查，避免多 Agent/多 worktree 频繁触发全量构建。
2. --mode full：使用系统临时目录下的跨 worktree 共享文件锁排队执行全量离线门禁，
   并限制 BLAS/OpenMP 线程数与进程优先级，防止并行工作区同时跑全量回归打满 CPU。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Sequence

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 变更路径前缀 -> 受影响的离线单元测试目录映射
PATH_TEST_MAPPING: Dict[str, List[str]] = {
    "app/api/egress": ["tests/unit/egress"],
    "app/api": ["tests/unit/api", "tests/unit/egress"],
    "app/core": ["tests/unit/core"],
    "domains/legal": ["tests/unit/legal"],
    "domains/hsa": ["tests/unit/core", "tests/unit/multi_agent"],
    "cores": ["tests/unit/core"],
    "scripts/run_parallel_gate.py": ["tests/unit/core/test_parallel_gate.py"],
}


def get_changed_files(repo_root: Path = PROJECT_ROOT, base_ref: str = "HEAD") -> List[str]:
    """获取当前工作区相对 base_ref 的变更及未跟踪文件（POSIX 相对路径）。"""
    changed: set[str] = set()
    cmds = [
        ["git", "diff", "--name-only", base_ref],
        ["git", "diff", "--name-only", "--cached"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ]
    for cmd in cmds:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                cleaned = line.strip().replace("\\", "/")
                if cleaned:
                    changed.add(cleaned)
    return sorted(changed)


def resolve_impacted_tests(
    changed_files: Sequence[str],
    repo_root: Path = PROJECT_ROOT,
) -> List[str]:
    """将变更文件列表映射为待执行的离线单元测试路径列表。"""
    targets: set[str] = set()
    for rel in changed_files:
        norm = rel.replace("\\", "/")
        if norm.startswith("tests/unit/") and norm.endswith(".py"):
            if (repo_root / norm).exists():
                targets.add(norm)
            continue
        for prefix, mapped in PATH_TEST_MAPPING.items():
            if norm.startswith(prefix):
                for candidate in mapped:
                    if (repo_root / candidate).exists():
                        targets.add(candidate)
    if not targets:
        # 兜底运行零成本的出口策略守卫，确保基本架构契约未破坏
        fallback = "tests/unit/egress"
        if (repo_root / fallback).exists():
            targets.add(fallback)
    return sorted(targets)


def build_capped_env(max_threads: int = 2) -> Dict[str, str]:
    """构造限制多线程库抢占 CPU 的子进程环境变量。"""
    env = os.environ.copy()
    cap = str(max(1, max_threads))
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        env[var] = cap
    return env


def _lock_file_path(repo_root: Path) -> Path:
    """基于 git common-dir（或仓库根目录）生成跨 worktree 共享锁路径。"""
    proc = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    key_source = proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else str(repo_root)
    digest = hashlib.sha256(os.path.abspath(key_source).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"argus_parallel_gate_{digest}.lock"


@contextmanager
def acquire_gate_lock(lock_path: Path) -> Iterator[None]:
    """跨进程/跨 worktree 文件锁，防止多个重型门禁并发打满 CPU。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _run_cmd(cmd: Sequence[str], env: Dict[str, str], repo_root: Path) -> int:
    print(f"[parallel-gate] $ {' '.join(cmd)}")
    proc = subprocess.run(list(cmd), cwd=str(repo_root), env=env, check=False)
    return proc.returncode


def run_fast_gate(base_ref: str, max_threads: int, dry_run: bool) -> int:
    """增量模式：仅针对变更影响的离线单测运行零 LLM 校验。"""
    changed = get_changed_files(PROJECT_ROOT, base_ref=base_ref)
    targets = resolve_impacted_tests(changed, PROJECT_ROOT)
    print(f"[parallel-gate] mode=fast | changed={len(changed)} | targets={targets}")
    if dry_run:
        return 0
    env = build_capped_env(max_threads=max_threads)
    return _run_cmd(
        [sys.executable, "-m", "pytest", *targets, "-m", "not basic", "-o", "addopts=", "-q"],
        env=env,
        repo_root=PROJECT_ROOT,
    )


def run_full_gate(max_threads: int, dry_run: bool) -> int:
    """全量模式：加跨 worktree 共享锁 + 限制线程数，顺序跑完离线全量门禁。"""
    lock_path = _lock_file_path(PROJECT_ROOT)
    print(f"[parallel-gate] mode=full | waiting lock: {lock_path}")
    if dry_run:
        return 0
    env = build_capped_env(max_threads=max_threads)
    commands: List[List[str]] = [
        [sys.executable, "scripts/code_quality_audit.py"],
        [sys.executable, "-m", "pytest", "tests/unit", "-o", "addopts=", "-q"],
        [sys.executable, "scripts/run_ci_eval.py", "--mode", "local", "--threshold", "0.90"],
    ]
    with acquire_gate_lock(lock_path):
        print(f"[parallel-gate] lock acquired: {lock_path}")
        for cmd in commands:
            code = _run_cmd(cmd, env=env, repo_root=PROJECT_ROOT)
            if code != 0:
                return code
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Argus 并行开发防过载与增量门禁调度器")
    parser.add_argument("--mode", choices=["fast", "full"], default="fast", help="fast=增量单测; full=加锁全量离线门禁")
    parser.add_argument("--base-ref", default="HEAD", help="git diff 基准引用 (默认 HEAD)")
    parser.add_argument("--max-threads", type=int, default=2, help="限制 BLAS/OpenMP 最大线程数")
    parser.add_argument("--dry-run", action="store_true", help="仅打印计划，不实际执行命令")
    args = parser.parse_args(argv)

    if args.mode == "fast":
        return run_fast_gate(base_ref=args.base_ref, max_threads=args.max_threads, dry_run=args.dry_run)
    return run_full_gate(max_threads=args.max_threads, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
