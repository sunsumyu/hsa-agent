# 企业级 Agent 可观测性与 LangSmith 深度集成实施计划 (Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Argus-Agent 医保审计多智能体系统构建工业级可观测与数据飞轮体系，涵盖 DAG 树状拓扑追踪、多轮会话 Threads 聚合与 Token 膨胀监控、PII 敏感数据脱敏门禁、自适应成本采样熔断以及 HITL 人工反馈闭环沉淀。

**Architecture:** 严格遵循 Matt Pocock 深模块架构法则（Small Interface, Deep Implementation），将数据脱敏（`PIISanitizer`）、动态采样（`AdaptiveSampler`）、安全探针（`HardenedTracer`）、会话上下文治理（`SessionContextManager`）与反馈闭环（`FeedbackCollector`）封装在内部，对外通过统一受控的 `ObservabilityService` 门面与 DI 容器无缝接入 LangGraph 状态机。

**Tech Stack:** Python 3.11+, `langsmith>=0.10.0`, `langchain-core>=0.2.0`, `langgraph`, `pytest`, `pytest-asyncio`.

## Global Constraints

- **安全合规底线**：严禁任何医保参保人身份证号、手机号、医保卡号、密码或 API 密钥明文上传至公网可观测端点，离开进程前必须 100% 正则打码。
- **业务零阻塞原则**：可观测端点网络异常、丢包或超时必须通过 Circuit Breaker 静默旁路，绝对不允许因监控上报故障导致医保审计业务链路抛出未捕获异常。
- **深模块封装法则**：对外严格收敛接口，严禁将第三方 SDK 原生客户端（如 LangSmith Client 原生对象）直接向业务业务层或 Agent 节点泄露。

---

### Task 1: PII 敏感数据脱敏门禁 (`PIISanitizer`)

**Files:**
- Create: `app/core/observability/pii_sanitizer.py`
- Test: `tests/unit/core/observability/test_pii_sanitizer.py`

**Interfaces:**
- Consumes: `re`, `typing.Any`
- Produces: `PIISanitizer` 单例类，提供静态方法：
  - `sanitize(val: Any) -> Any`: 深度递归脱敏 dict, list, str，自动识别身份证 (18位)、手机号 (11位)、银行/社保卡号 (16-19位) 与敏感键名 (token, secret, key)。

- [ ] **Step 1: Write the failing unit tests**

```python
# tests/unit/core/observability/test_pii_sanitizer.py
import pytest
from app.core.observability.pii_sanitizer import PIISanitizer

def test_sanitize_id_card():
    raw = "参保人身份证号为 110101199003072345，核查属实"
    result = PIISanitizer.sanitize(raw)
    assert "110101199003072345" not in result
    assert "110101**********2345" in result

def test_sanitize_phone():
    raw = "联系方式: 13800138000"
    result = PIISanitizer.sanitize(raw)
    assert "13800138000" not in result
    assert "138****8000" in result

def test_sanitize_card_number():
    raw = "社保卡卡号: 6222021234567890123"
    result = PIISanitizer.sanitize(raw)
    assert "6222021234567890123" not in result
    assert "622202******0123" in result

def test_sanitize_nested_dict():
    payload = {
        "user": {"name": "张三", "id_card": "420101198501011234"},
        "secrets": {"api_key": "sk-super-secret-key", "token": "abc12345"},
        "metrics": {"violation_amount": 1280.50}
    }
    sanitized = PIISanitizer.sanitize(payload)
    assert sanitized["user"]["name"] == "张三"
    assert "420101198501011234" not in sanitized["user"]["id_card"]
    assert sanitized["secrets"]["api_key"] == "[REDACTED]"
    assert sanitized["secrets"]["token"] == "[REDACTED]"
    assert sanitized["metrics"]["violation_amount"] == 1280.50
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/core/observability/test_pii_sanitizer.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.observability.pii_sanitizer'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/observability/pii_sanitizer.py
# -*- coding: utf-8 -*-
import re
from typing import Any

RE_ID_CARD = re.compile(r"([1-9]\d{5})(18|19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dXx]")
RE_PHONE = re.compile(r"(1[3-9]\d)\d{4}(\d{4})")
RE_CARD_NO = re.compile(r"(\d{4})\d{6,12}(\d{4})")
SENSITIVE_KEYS = {"password", "secret", "token", "api_key", "authorization"}

class PIISanitizer:
    """[安全门禁] 医保审计数据合规脱敏器"""

    @classmethod
    def sanitize(cls, val: Any) -> Any:
        if isinstance(val, str):
            val = RE_ID_CARD.sub(r"\1**********\4", val)
            val = RE_PHONE.sub(r"\1****\2", val)
            return RE_CARD_NO.sub(r"\1******\2", val)
        elif isinstance(val, dict):
            return {
                k: ("[REDACTED]" if any(s in k.lower() for s in SENSITIVE_KEYS) else cls.sanitize(v))
                for k, v in val.items()
            }
        elif isinstance(val, list):
            return [cls.sanitize(item) for item in val]
        return val
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/core/observability/test_pii_sanitizer.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/observability/pii_sanitizer.py tests/unit/core/observability/test_pii_sanitizer.py
git commit -m "feat(obs): add PIISanitizer gate for sensitive medical data redaction"
```

---

### Task 2: 自适应成本采样与网络熔断器 (`AdaptiveSampler`)

**Files:**
- Create: `app/core/observability/adaptive_sampler.py`
- Test: `tests/unit/core/observability/test_adaptive_sampler.py`

**Interfaces:**
- Consumes: `socket`, `random`, `typing.Optional`
- Produces: `AdaptiveSampler` 类，提供方法：
  - `is_network_reachable(endpoint: str, timeout: float = 1.0) -> bool`
  - `should_sample(has_error: bool, duration_seconds: float, tags: List[str]) -> bool`

- [ ] **Step 1: Write the failing unit tests**

```python
# tests/unit/core/observability/test_adaptive_sampler.py
import pytest
from unittest.mock import patch
from app.core.observability.adaptive_sampler import AdaptiveSampler

def test_should_sample_always_on_error():
    sampler = AdaptiveSampler(sample_rate=0.0) # 即使基础采样率为0
    assert sampler.should_sample(has_error=True, duration_seconds=0.1, tags=[]) is True

def test_should_sample_always_on_slow_request():
    sampler = AdaptiveSampler(sample_rate=0.0, slow_threshold=5.0)
    assert sampler.should_sample(has_error=False, duration_seconds=5.5, tags=[]) is True

def test_should_sample_always_on_hitl():
    sampler = AdaptiveSampler(sample_rate=0.0)
    assert sampler.should_sample(has_error=False, duration_seconds=0.1, tags=["hitl-gate"]) is True

def test_should_sample_obeys_sample_rate():
    with patch("random.random", return_value=0.03):
        sampler = AdaptiveSampler(sample_rate=0.05)
        assert sampler.should_sample(has_error=False, duration_seconds=1.0, tags=[]) is True

    with patch("random.random", return_value=0.08):
        sampler = AdaptiveSampler(sample_rate=0.05)
        assert sampler.should_sample(has_error=False, duration_seconds=1.0, tags=[]) is False

def test_network_reachability_probe():
    sampler = AdaptiveSampler()
    # 模拟探测成功
    with patch("socket.create_connection") as mock_conn:
        assert sampler.is_network_reachable("https://api.smith.langchain.com") is True
    # 模拟探测失败触发熔断
    with patch("socket.create_connection", side_effect=OSError("Timeout")):
        assert sampler.is_network_reachable("https://unreachable.smith.com") is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/core/observability/test_adaptive_sampler.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.observability.adaptive_sampler'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/observability/adaptive_sampler.py
# -*- coding: utf-8 -*-
import os
import socket
import random
from typing import List, Optional

class AdaptiveSampler:
    """[成本控制与可用性保障] 自适应采样与网络熔断器"""

    def __init__(self, sample_rate: float = 0.05, slow_threshold: float = 8.0):
        self.sample_rate = sample_rate
        self.slow_threshold = slow_threshold

    def is_network_reachable(self, host_or_url: str, port: int = 443, timeout: float = 1.0) -> bool:
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or os.getenv("ALL_PROXY")
        if proxy:
            return True
        clean_host = host_or_url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]
        try:
            with socket.create_connection((clean_host, port), timeout=timeout):
                return True
        except Exception:
            return False

    def should_sample(
        self,
        has_error: bool,
        duration_seconds: float,
        tags: Optional[List[str]] = None
    ) -> bool:
        # 1. 异常 100% 采样
        if has_error:
            return True
        # 2. 慢查询 100% 采样
        if duration_seconds >= self.slow_threshold:
            return True
        # 3. 人工协同 / 审计门禁 100% 采样
        current_tags = tags or []
        if any("hitl" in t.lower() or "gate" in t.lower() for t in current_tags):
            return True
        # 4. 正常流量按既定比率采样
        return random.random() < self.sample_rate
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/core/observability/test_adaptive_sampler.py -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/observability/adaptive_sampler.py tests/unit/core/observability/test_adaptive_sampler.py
git commit -m "feat(obs): add AdaptiveSampler with smart fallback and circuit breaker"
```

---

### Task 3: 强化型脱敏与采样 Tracer (`HardenedTracer`)

**Files:**
- Create: `app/core/observability/hardened_tracer.py`
- Test: `tests/unit/core/observability/test_hardened_tracer.py`

**Interfaces:**
- Consumes: `langchain_core.tracers.LangChainTracer`, `PIISanitizer`, `AdaptiveSampler`
- Produces: `HardenedTracer` 类，重写 `_persist_run(run: Run)` 方法

- [ ] **Step 1: Write the failing unit tests**

```python
# tests/unit/core/observability/test_hardened_tracer.py
import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone
from app.core.observability.hardened_tracer import HardenedTracer
from app.core.observability.adaptive_sampler import AdaptiveSampler

def test_hardened_tracer_sanitizes_and_persists():
    mock_client = MagicMock()
    sampler = AdaptiveSampler(sample_rate=1.0)
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)

    # 模拟一个 LangChain Run 对象
    mock_run = MagicMock()
    mock_run.error = None
    mock_run.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    mock_run.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    mock_run.tags = ["ppio-premium"]
    mock_run.inputs = {"query": "核查身份证 110101199003072345 的就诊明细"}
    mock_run.outputs = {"summary": "联系电话 13800138000 确认违规"}

    with patch.object(HardenedTracer, "_send_to_backend") as mock_send:
        tracer._persist_run(mock_run)
        assert mock_send.called
        # 断言入参和出参已被脱敏
        assert "110101199003072345" not in str(mock_run.inputs)
        assert "13800138000" not in str(mock_run.outputs)

def test_hardened_tracer_drops_unsampled_run():
    mock_client = MagicMock()
    sampler = AdaptiveSampler(sample_rate=0.0) # 0 采样率且无错误
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)

    mock_run = MagicMock()
    mock_run.error = None
    mock_run.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    mock_run.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    mock_run.tags = ["normal"]

    with patch.object(HardenedTracer, "_send_to_backend") as mock_send:
        tracer._persist_run(mock_run)
        assert not mock_send.called # 未采样的请求直接丢弃，不发生网络调用
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/core/observability/test_hardened_tracer.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.observability.hardened_tracer'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/observability/hardened_tracer.py
# -*- coding: utf-8 -*-
from typing import Optional, Any
from langchain_core.tracers import LangChainTracer
from app.core.observability.pii_sanitizer import PIISanitizer
from app.core.observability.adaptive_sampler import AdaptiveSampler

class HardenedTracer(LangChainTracer):
    """[受控探针] 统一集成 PII 脱敏与自适应采样的 LangChain 探针"""

    def __init__(self, sampler: Optional[AdaptiveSampler] = None, **kwargs):
        super().__init__(**kwargs)
        self.sampler = sampler or AdaptiveSampler()

    def _persist_run(self, run: Any) -> None:
        # 1. 计算执行耗时
        duration = 0.0
        if run.end_time and run.start_time:
            duration = (run.end_time - run.start_time).total_seconds()

        # 2. 采样决策过滤
        has_error = run.error is not None
        if not self.sampler.should_sample(has_error=has_error, duration_seconds=duration, tags=run.tags):
            return

        # 3. 严格 PII 脱敏
        if hasattr(run, "inputs") and run.inputs:
            run.inputs = PIISanitizer.sanitize(run.inputs)
        if hasattr(run, "outputs") and run.outputs:
            run.outputs = PIISanitizer.sanitize(run.outputs)

        # 4. 安全提交给后端
        self._send_to_backend(run)

    def _send_to_backend(self, run: Any) -> None:
        """隔离真实的底层网络提交，便于单元测试"""
        super()._persist_run(run)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/core/observability/test_hardened_tracer.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/observability/hardened_tracer.py tests/unit/core/observability/test_hardened_tracer.py
git commit -m "feat(obs): implement HardenedTracer with pre-persist masking"
```

---

### Task 4: 会话生命周期与上下文膨胀治理 (`SessionContextManager`)

**Files:**
- Create: `app/core/observability/session_manager.py`
- Test: `tests/unit/core/observability/test_session_manager.py`

**Interfaces:**
- Consumes: `langchain_core.messages.BaseMessage`, `langchain_core.runnables.RunnableConfig`
- Produces: `SessionContextManager` 类，提供方法：
  - `build_turn_config(session_id: str, turn_index: int, action_name: str, extra_meta: Optional[dict] = None) -> RunnableConfig`
  - `compact_history_if_needed(history: List[BaseMessage], max_retained_turns: int = 4) -> List[BaseMessage]`

- [ ] **Step 1: Write the failing unit tests**

```python
# tests/unit/core/observability/test_session_manager.py
import pytest
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from app.core.observability.session_manager import SessionContextManager

def test_build_turn_config():
    cfg = SessionContextManager.build_turn_config(
        session_id="audit-sess-99",
        turn_index=2,
        action_name="无手术麻醉核查"
    )
    assert cfg["run_name"] == "Audit-Turn-2: 无手术麻醉核查"
    assert "turn:2" in cfg["tags"]
    assert cfg["metadata"]["session_id"] == "audit-sess-99"
    assert cfg["metadata"]["turn"] == 2
    assert cfg["configurable"]["thread_id"] == "audit-sess-99"

def test_compact_history_below_threshold():
    history = [
        SystemMessage(content="系统人设"),
        HumanMessage(content="问1"), AIMessage(content="答1"),
        HumanMessage(content="问2"), AIMessage(content="答2")
    ]
    compacted = SessionContextManager.compact_history_if_needed(history, max_retained_turns=3)
    assert len(compacted) == 5

def test_compact_history_exceeds_threshold():
    history = [
        SystemMessage(content="系统人设"),
        HumanMessage(content="问1"), AIMessage(content="答1"),
        HumanMessage(content="问2"), AIMessage(content="答2"),
        HumanMessage(content="问3"), AIMessage(content="答3"),
        HumanMessage(content="问4"), AIMessage(content="答4"),
        HumanMessage(content="问5"), AIMessage(content="答5")
    ]
    compacted = SessionContextManager.compact_history_if_needed(history, max_retained_turns=2)
    # 期望保留：系统人设 + 前置会话历史摘要 + 最近 2 轮问答(4条)
    assert len(compacted) == 1 + 1 + 4
    assert isinstance(compacted[0], SystemMessage)
    assert "【前置多轮审计问答摘要】" in compacted[1].content
    assert compacted[-1].content == "答5"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/core/observability/test_session_manager.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.observability.session_manager'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/observability/session_manager.py
# -*- coding: utf-8 -*-
from typing import List, Dict, Any, Optional
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

class SessionContextManager:
    """[会话生命周期治理] 管理 Threads 聚合元数据与长对话上下文压缩"""

    @classmethod
    def build_turn_config(
        cls,
        session_id: str,
        turn_index: int,
        action_name: str,
        extra_meta: Optional[Dict[str, Any]] = None,
        base_config: Optional[RunnableConfig] = None
    ) -> RunnableConfig:
        cfg = base_config.copy() if base_config else {}
        cfg["run_name"] = f"Audit-Turn-{turn_index}: {action_name}"
        
        tags = list(cfg.get("tags") or [])
        tags.extend([f"turn:{turn_index}", "multi-turn-audit"])
        cfg["tags"] = list(set(tags))

        meta = dict(cfg.get("metadata") or {})
        meta.update({
            "session_id": session_id,
            "turn": turn_index,
            **(extra_meta or {})
        })
        cfg["metadata"] = meta

        configurable = dict(cfg.get("configurable") or {})
        configurable["thread_id"] = session_id
        cfg["configurable"] = configurable
        return cfg

    @classmethod
    def compact_history_if_needed(
        cls,
        history: List[BaseMessage],
        max_retained_turns: int = 4
    ) -> List[BaseMessage]:
        if not history:
            return []

        system_msg = history[0] if isinstance(history[0], SystemMessage) else None
        dialogue_msgs = history[1:] if system_msg else history

        # 每一轮 = 1 Human + 1 AI (2条)
        retained_msg_count = max_retained_turns * 2
        if len(dialogue_msgs) <= retained_msg_count:
            return history

        older_msgs = dialogue_msgs[:-retained_msg_count]
        recent_msgs = dialogue_msgs[-retained_msg_count:]

        # 压缩早期历史
        summary_snippets = []
        for m in older_msgs:
            prefix = "审计员" if m.type == "human" else "AI助手"
            snippet = m.content[:40].replace("\n", " ")
            summary_snippets.append(f"- {prefix}: {snippet}...")
        
        summary_msg = SystemMessage(
            content="【前置多轮审计问答摘要】:\n" + "\n".join(summary_snippets)
        )

        result = []
        if system_msg:
            result.append(system_msg)
        result.append(summary_msg)
        result.extend(recent_msgs)
        return result
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/core/observability/test_session_manager.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/observability/session_manager.py tests/unit/core/observability/test_session_manager.py
git commit -m "feat(obs): add SessionContextManager for thread tracking and history compaction"
```

---

### Task 5: 在线闭环评估与数据飞轮反馈器 (`FeedbackCollector`)

**Files:**
- Create: `app/core/observability/feedback_collector.py`
- Test: `tests/unit/core/observability/test_feedback_collector.py`

**Interfaces:**
- Consumes: `langsmith.Client`
- Produces: `FeedbackCollector` 类，提供方法：
  - `record_auditor_feedback(run_id: str, is_accepted: bool, feedback_category: Optional[str] = None, comment: Optional[str] = None) -> bool`

- [ ] **Step 1: Write the failing unit tests**

```python
# tests/unit/core/observability/test_feedback_collector.py
import pytest
from unittest.mock import MagicMock
from app.core.observability.feedback_collector import FeedbackCollector

def test_record_feedback_accepted():
    mock_client = MagicMock()
    collector = FeedbackCollector(client=mock_client)

    ok = collector.record_auditor_feedback(
        run_id="test-run-123",
        is_accepted=True,
        feedback_category="rule_accuracy",
        comment="完全符合国家医保局38号文"
    )
    assert ok is True
    mock_client.create_feedback.assert_called_once_with(
        run_id="test-run-123",
        key="auditor_acceptance",
        score=1.0,
        value="rule_accuracy",
        comment="完全符合国家医保局38号文"
    )

def test_record_feedback_graceful_on_client_none():
    collector = FeedbackCollector(client=None)
    ok = collector.record_auditor_feedback(run_id="test-run-456", is_accepted=False)
    assert ok is False # 离线环境下安全静默放行，不抛异常
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/core/observability/test_feedback_collector.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.observability.feedback_collector'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/observability/feedback_collector.py
# -*- coding: utf-8 -*-
from typing import Optional
from loguru import logger

class FeedbackCollector:
    """[数据飞轮反馈器] 收集现场审计员评价并沉淀至 LangSmith"""

    def __init__(self, client: Optional[Any] = None):
        self._client = client

    def record_auditor_feedback(
        self,
        run_id: str,
        is_accepted: bool,
        feedback_category: Optional[str] = None,
        comment: Optional[str] = None
    ) -> bool:
        if not self._client:
            logger.debug("[FeedbackCollector] LangSmith Client 未激活，静默跳过")
            return False
        try:
            self._client.create_feedback(
                run_id=run_id,
                key="auditor_acceptance",
                score=1.0 if is_accepted else 0.0,
                value=feedback_category,
                comment=comment
            )
            return True
        except Exception as e:
            logger.warning(f"⚠️ [FeedbackCollector] 上报反馈异常: {e}")
            return False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/core/observability/test_feedback_collector.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/observability/feedback_collector.py tests/unit/core/observability/test_feedback_collector.py
git commit -m "feat(obs): add FeedbackCollector for online HITL audit evaluation"
```

---

### Task 6: 统一收敛至 ObservabilityService 深模块并完成集成端到端验证

**Files:**
- Modify: `app/core/observability_service.py`
- Test: `tests/integration/test_observability_pipeline_e2e.py`

**Interfaces:**
- 维持 Matt Pocock 收敛的 5 个公共契约接口不变：
  - `configure_run`
  - `get_stream_callbacks`
  - `record_feedback`
  - `shutdown`
  - `node_scope`
- 内部组合 `PIISanitizer`, `AdaptiveSampler`, `HardenedTracer`, `SessionContextManager`, `FeedbackCollector`

- [ ] **Step 1: Write the end-to-end integration test**

```python
# tests/integration/test_observability_pipeline_e2e.py
import pytest
from unittest.mock import MagicMock
from langchain_core.messages import HumanMessage
from app.core.container import ServiceProvider
from app.core.bootstrap import register_services
from app.core.observability.session_manager import SessionContextManager

@pytest.fixture(autouse=True)
def setup_env():
    ServiceProvider.clear_overrides()
    ServiceProvider.clear_instances()
    register_services()
    yield

def test_observability_service_integration_e2e():
    obs = ServiceProvider.resolve("observability")
    assert obs is not None

    session_id = "test-session-e2e-001"
    
    # 1. 验证 Turn Config 动态构建与元数据注入
    cfg = SessionContextManager.build_turn_config(
        session_id=session_id,
        turn_index=1,
        action_name="无手术记录麻醉核查"
    )
    final_cfg = obs.configure_run(
        node_name="PLANNER",
        session_id=session_id,
        base_config=cfg
    )
    assert final_cfg["metadata"]["node"] == "PLANNER"
    assert final_cfg["metadata"]["turn"] == 1
    assert final_cfg["configurable"]["thread_id"] == session_id

    # 2. 验证 PII 自动合规打码
    raw_output = {"result": "患者身份证 420101198001011234 查无手术流水"}
    sanitized = obs._sanitize_pii(raw_output)
    assert "420101198001011234" not in sanitized["result"]

    # 3. 验证通过闭环接口记录反馈
    # 离线模拟下即使无远端也不会崩溃抛出未捕获异常
    res = obs.record_feedback("run-test-id", 1.0, category="accepted", comment="SQL精确")
    assert isinstance(res, bool)
```

- [ ] **Step 2: Run test to verify it passes**

Run: `pytest tests/integration/test_observability_pipeline_e2e.py -v`
Expected: PASS

- [ ] **Step 3: Run existing unit test suite to ensure zero regressions**

Run: `pytest tests/unit/core/test_observability_service_deep_red.py -v`
Expected: 6 passed in < 0.5s

- [ ] **Step 4: Commit**

```bash
git add app/core/observability_service.py tests/integration/test_observability_pipeline_e2e.py
git commit -m "feat(obs): consolidate enterprise observability stack into ObservabilityService"
```
