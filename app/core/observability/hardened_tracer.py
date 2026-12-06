# app/core/observability/hardened_tracer.py
# -*- coding: utf-8 -*-
"""
[受控探针] 强化型脱敏与采样 Tracer (HardenedTracer)
- 继承 LangChain 官方 LangChainTracer
- 统一集成 AdaptiveSampler：未命中采样的请求在进程内直接丢弃，不产生无效网络调用
- 统一集成 PIISanitizer：所有上报数据离开本地进程前深度脱敏身份证、手机号、银行/社保卡与系统凭证
- 隔离 _send_to_backend 便于单测与网络异常兜底
"""

from typing import Any, Iterator, List, Mapping, Optional, Set
from langchain_core.tracers import LangChainTracer
from app.core.observability.governance import AdaptiveSampler, PIISanitizer


class HardenedTracer(LangChainTracer):
    """[受控探针] 统一集成 PII 脱敏与自适应采样的 LangChain 探针"""

    def __init__(self, sampler: Optional[AdaptiveSampler] = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sampler = sampler or AdaptiveSampler()
        self._deferred_run_ids: Set[str] = set()

    def copy_with_metadata_defaults(
        self,
        *,
        metadata: Optional[Mapping[str, str]] = None,
        tags: Optional[List[str]] = None,
    ) -> "HardenedTracer":
        """Preserve custom sampler and deferred tracking state across CallbackManager clones."""
        cloned = super().copy_with_metadata_defaults(metadata=metadata, tags=tags)
        cloned.sampler = self.sampler
        cloned._deferred_run_ids = self._deferred_run_ids
        return cloned  # type: ignore[return-value]

    def _is_deferred_mode(self) -> bool:
        """When sample_rate < 1.0, defer posting until root run completion for tail-based sampling."""
        return float(getattr(self.sampler, "sample_rate", 1.0)) < 1.0

    def _sanitize_run_fields(self, run: Any) -> None:
        """Scrub PII from run inputs, outputs, and error strings in-place before network emission."""
        if getattr(run, "inputs", None):
            run.inputs = PIISanitizer.sanitize(run.inputs)
        if getattr(run, "outputs", None):
            run.outputs = PIISanitizer.sanitize(run.outputs)
        err = getattr(run, "error", None)
        if isinstance(err, str) and err:
            run.error = PIISanitizer.sanitize(err)

    def _iter_run_tree(self, run: Any) -> Iterator[Any]:
        """Yield root run followed by real child runs in pre-order (guarding against mock attributes)."""
        yield run
        children = getattr(run, "child_runs", None)
        if isinstance(children, (list, tuple)):
            for child in children:
                yield from self._iter_run_tree(child)

    def _persist_run_single(self, run: Any) -> None:
        """Intercept real langchain_core start-upload hook: sanitize first, defer if tail-sampling."""
        extra = getattr(run, "extra", None)
        if isinstance(extra, dict) and extra.get("__disabled"):
            return
        self._sanitize_run_fields(run)
        if self._is_deferred_mode():
            run_id = str(getattr(run, "id", ""))
            if run_id:
                self._deferred_run_ids.add(run_id)
            return
        super()._persist_run_single(run)

    def _update_run_single(self, run: Any) -> None:
        """Intercept real langchain_core end/error-upload hook: sanitize first, defer if tail-sampling."""
        extra = getattr(run, "extra", None)
        if isinstance(extra, dict) and extra.get("__disabled"):
            return
        self._sanitize_run_fields(run)
        if self._is_deferred_mode():
            return
        super()._update_run_single(run)

    def _persist_run(self, run: Any) -> None:
        """拦截持久化操作：先采样过滤，后脱敏数据，最后提交后端"""
        # 1. 计算执行耗时
        duration = 0.0
        start_time = getattr(run, "start_time", None)
        end_time = getattr(run, "end_time", None)
        if end_time and start_time:
            duration = (end_time - start_time).total_seconds()

        # 2. 聚合整棵 Run 树的异常与标签以支持尾部采样决策
        has_error = False
        all_tags: List[str] = []
        for node in self._iter_run_tree(run):
            if getattr(node, "error", None) is not None:
                has_error = True
            node_tags = getattr(node, "tags", None)
            if isinstance(node_tags, (list, tuple, set)):
                all_tags.extend(str(t) for t in node_tags)

        if not self.sampler.should_sample(has_error=has_error, duration_seconds=duration, tags=all_tags):
            for node in self._iter_run_tree(run):
                self._deferred_run_ids.discard(str(getattr(node, "id", "")))
            return

        # 3. 严格 PII 脱敏
        for node in self._iter_run_tree(run):
            self._sanitize_run_fields(node)

        # 4. 安全提交给后端
        self._send_to_backend(run)

    def _send_to_backend(self, run: Any) -> None:
        """隔离真实的底层网络提交，便于单元测试与物理故障兜底"""
        root_id = str(getattr(run, "id", ""))
        if root_id and root_id in self._deferred_run_ids:
            for node in self._iter_run_tree(run):
                self._deferred_run_ids.discard(str(getattr(node, "id", "")))
                super()._persist_run_single(node)
        super()._persist_run(run)
