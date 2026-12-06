"""
app/core/protocol/structured_output_guard.py
============================================
Unified structured output parsing, local JSON repair, ValidationError-driven
bounded LLM repair, and deterministic fallback gateway.
"""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Dict, Generic, List, Literal, Optional, Sequence, Tuple, Type, TypeVar

from loguru import logger
from pydantic import BaseModel, Field, ValidationError

T = TypeVar("T", bound=BaseModel)

_THOUGHT_BLOCK_RE = re.compile(r"<(?:thought|think)>.*?</(?:thought|think)>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_ENGLISH_LEAK_PREFIXES = (
    "let me analyze",
    "i need to",
    "planning:",
    "first, let's",
    "step 1:",
    "here is the",
    "to analyze this",
)


class StructuredOutputPolicy(BaseModel):
    """Execution policy controlling extraction, repair retries, and schema guards."""

    tag_name: Optional[str] = None
    max_repair_retries: int = Field(default=1, ge=0, le=2)
    allow_json_repair: bool = True
    prefer_native_schema: bool = False
    reject_english_draft_leak: bool = True


class StructuredOutputResult(BaseModel, Generic[T]):
    """Envelope describing parsed output, provenance mode, attempts, and errors."""

    value: Optional[T] = None
    raw_data: Optional[Dict[str, Any]] = None
    source: Literal["native", "parsed", "repaired_local", "repaired_llm", "fallback"] = "fallback"
    attempts: int = 1
    validation_errors: List[str] = Field(default_factory=list)


def has_english_draft_leakage(text: str) -> bool:
    """Detect English meta-planning leakage or missing Chinese content in model output."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if any(lowered.startswith(prefix) or f"\n{prefix}" in lowered for prefix in _ENGLISH_LEAK_PREFIXES):
        return True
    if len(cleaned) > 40:
        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", cleaned))
        if cjk_count < 4:
            return True
    return False


def strip_thought_blocks(text: str) -> str:
    """Strip <think> and <thought> scratchpad blocks from model output."""
    return _THOUGHT_BLOCK_RE.sub("", text or "").strip()


def extract_json_snippet(raw_text: str, tag_name: Optional[str] = None) -> Optional[str]:
    """Extract JSON payload from optional XML tag or outermost braces after stripping thoughts."""
    cleaned = strip_thought_blocks(raw_text)
    if not cleaned:
        return None
    if tag_name:
        pattern = rf"<{re.escape(tag_name)}>\s*(.*?)\s*</{re.escape(tag_name)}>"
        match = re.search(pattern, cleaned, re.DOTALL | re.IGNORECASE)
        if not match:
            return None
        inner = _CODE_FENCE_RE.sub("", match.group(1).strip()).strip()
        return inner or None
    unfenced = _CODE_FENCE_RE.sub("", cleaned).strip()
    start, end = unfenced.find("{"), unfenced.rfind("}")
    if start == -1:
        return None
    return unfenced[start : end + 1] if end > start else unfenced[start:]


def parse_json_resilient(
    snippet: str,
    *,
    allow_json_repair: bool = True,
) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    """Parse JSON dict with strict json.loads first and json_repair fallback when enabled."""
    if not snippet or not snippet.strip():
        return None, "failed", "empty JSON snippet"
    try:
        parsed = json.loads(snippet)
        if isinstance(parsed, dict):
            return parsed, "parsed", None
        return None, "failed", f"expected JSON object, got {type(parsed).__name__}"
    except ValueError as json_exc:
        if not allow_json_repair:
            return None, "failed", str(json_exc)
        try:
            import json_repair

            repaired = json_repair.loads(snippet)
            if isinstance(repaired, dict):
                return repaired, "repaired_local", None
            return None, "failed", f"json_repair returned {type(repaired).__name__}"
        except Exception as repair_exc:
            logger.debug(f"[StructuredOutputGuard] json_repair failed: {repair_exc}")
            return None, "failed", f"{json_exc}; repair={repair_exc}"


def format_validation_errors(exc: ValidationError) -> List[str]:
    """Format Pydantic ValidationError entries into compact 'field: message' strings."""
    formatted: List[str] = []
    for err in exc.errors()[:8]:
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        formatted.append(f"{loc}: {err.get('msg', 'invalid value')}")
    return formatted or [str(exc)[:200]]


def build_repair_prompt(
    raw_output: str,
    errors: Sequence[str],
    schema_cls: Type[BaseModel],
    tag_name: Optional[str] = None,
) -> str:
    """Build a concise Chinese correction prompt targeting exact validation failures."""
    fields = ", ".join(schema_cls.model_fields.keys())
    err_lines = "\n".join(f"- {e}" for e in errors[:8]) or "- 未提取到有效 JSON 对象"
    wrap_hint = f"请将修正后的 JSON 严格包裹在 <{tag_name}>...</{tag_name}> 中。" if tag_name else "请只输出合法 JSON 对象。"
    snippet = strip_thought_blocks(raw_output)[:600]
    return (
        f"上一次结构化输出校验失败，请仅修复以下问题后重新输出，不要输出英文草稿：\n"
        f"【校验错误】：\n{err_lines}\n"
        f"【目标字段】：{fields}\n"
        f"【输出要求】：{wrap_hint}\n"
        f"【原输出片段】：{snippet}"
    )


class StructuredOutputGuard:
    """Four-layer structured output parser, bounded LLM repairer, and fallback coordinator."""

    def _try_validate(
        self,
        raw_text: str,
        schema_cls: Type[T],
        policy: StructuredOutputPolicy,
        normalizer: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]],
    ) -> Tuple[Optional[T], Optional[Dict[str, Any]], str, List[str]]:
        if policy.reject_english_draft_leak and has_english_draft_leakage(raw_text):
            return None, None, "failed", ["detected English draft leakage or missing Chinese content"]
        snippet = extract_json_snippet(raw_text, tag_name=policy.tag_name)
        if not snippet:
            target = f"<{policy.tag_name}>" if policy.tag_name else "JSON object"
            return None, None, "failed", [f"missing {target} payload"]
        data, mode, err = parse_json_resilient(snippet, allow_json_repair=policy.allow_json_repair)
        if data is None:
            return None, None, "failed", [err or "failed to parse JSON"]
        try:
            normalized = normalizer(data) if normalizer is not None else data
            validated = schema_cls.model_validate(normalized)
            return validated, normalized, mode, []
        except ValidationError as exc:
            return None, data, "failed", format_validation_errors(exc)
        except Exception as exc:
            return None, data, "failed", [f"normalization error: {exc}"]

    async def parse_or_repair(
        self,
        *,
        raw_text: str,
        schema_cls: Type[T],
        policy: Optional[StructuredOutputPolicy] = None,
        repair_caller: Optional[Callable[[str], Awaitable[Any]]] = None,
        normalizer: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        fallback_fn: Optional[Callable[[List[str]], T]] = None,
    ) -> StructuredOutputResult[T]:
        """Parse text locally, optionally retry with exact ValidationError feedback, or fallback."""
        pol = policy or StructuredOutputPolicy()
        all_errors: List[str] = []
        current_text = raw_text
        attempts = 1

        value, raw_data, mode, errors = self._try_validate(current_text, schema_cls, pol, normalizer)
        if value is not None:
            src: Literal["parsed", "repaired_local"] = "repaired_local" if mode == "repaired_local" else "parsed"
            return StructuredOutputResult[T](value=value, raw_data=raw_data, source=src, attempts=1)
        all_errors.extend(errors)

        if repair_caller is not None and pol.max_repair_retries > 0:
            for _ in range(pol.max_repair_retries):
                attempts += 1
                prompt = build_repair_prompt(current_text, errors, schema_cls, tag_name=pol.tag_name)
                try:
                    resp = await repair_caller(prompt)
                    current_text = str(getattr(resp, "content", resp) or "")
                except Exception as exc:
                    logger.warning(f"[StructuredOutputGuard] repair_caller failed on attempt {attempts}: {exc}")
                    errors = [f"repair_caller error: {exc}"]
                    all_errors.extend(errors)
                    break
                value, raw_data, _, errors = self._try_validate(current_text, schema_cls, pol, normalizer)
                if value is not None:
                    return StructuredOutputResult[T](
                        value=value,
                        raw_data=raw_data,
                        source="repaired_llm",
                        attempts=attempts,
                        validation_errors=all_errors,
                    )
                all_errors.extend(errors)

        fallback_val = fallback_fn(all_errors) if fallback_fn is not None else None
        return StructuredOutputResult[T](
            value=fallback_val,
            raw_data=raw_data,
            source="fallback",
            attempts=attempts,
            validation_errors=all_errors,
        )

    async def invoke_native_or_guarded(
        self,
        *,
        llm: Any,
        messages: Sequence[Any],
        schema_cls: Type[T],
        policy: Optional[StructuredOutputPolicy] = None,
        normalizer: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        fallback_fn: Optional[Callable[[List[str]], T]] = None,
        config: Optional[Any] = None,
    ) -> StructuredOutputResult[T]:
        """Try native with_structured_output when preferred, then fall back to text + parse_or_repair."""
        pol = policy or StructuredOutputPolicy()
        native_errors: List[str] = []
        if pol.prefer_native_schema and hasattr(llm, "with_structured_output"):
            try:
                structured_llm = llm.with_structured_output(schema_cls)
                native_out = (
                    await structured_llm.ainvoke(list(messages), config=config)
                    if config is not None
                    else await structured_llm.ainvoke(list(messages))
                )
                if isinstance(native_out, schema_cls):
                    return StructuredOutputResult[T](value=native_out, source="native", attempts=1)
                validated = schema_cls.model_validate(native_out)
                return StructuredOutputResult[T](value=validated, source="native", attempts=1)
            except Exception as exc:
                logger.warning(f"[StructuredOutputGuard] native structured output failed, falling back: {exc}")
                native_errors.append(f"native schema error: {exc}")

        resp = (
            await llm.ainvoke(list(messages), config=config)
            if config is not None
            else await llm.ainvoke(list(messages))
        )
        raw_text = str(getattr(resp, "content", resp) or "")

        async def _repair_via_llm(repair_prompt: str) -> Any:
            from langchain_core.messages import HumanMessage

            repair_msgs = list(messages) + [HumanMessage(content=repair_prompt)]
            return (
                await llm.ainvoke(repair_msgs, config=config)
                if config is not None
                else await llm.ainvoke(repair_msgs)
            )

        res = await self.parse_or_repair(
            raw_text=raw_text,
            schema_cls=schema_cls,
            policy=pol,
            repair_caller=_repair_via_llm if pol.max_repair_retries > 0 else None,
            normalizer=normalizer,
            fallback_fn=fallback_fn,
        )
        if native_errors:
            res.validation_errors = native_errors + list(res.validation_errors)
        return res


structured_output_guard = StructuredOutputGuard()
