# -*- coding: utf-8 -*-
"""
tests/unit/core/observability/test_langsmith_integration_hardening.py
======================================================================
Unit tests for LangSmith integration hardening:
- LANGSMITH_SAMPLE_RATE default (1.0) & env override
- Network reachability check before setting LANGSMITH_TRACING / LANGCHAIN_TRACING_V2
- configure_run() immutability & callback deduplication
- shutdown() LangSmith client/tracer flush
- EndpointPingProbe suppression under tracing_context(enabled=False)
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.core.observability_service import ObservabilityService


def test_observability_sample_rate_env_and_default(monkeypatch):
    monkeypatch.setenv("DISABLE_PHOENIX", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_SAMPLE_RATE", raising=False)

    obs_default = ObservabilityService()
    assert obs_default.sample_rate == 1.0

    monkeypatch.setenv("LANGSMITH_SAMPLE_RATE", "0.25")
    obs_custom = ObservabilityService()
    assert obs_custom.sample_rate == 0.25


def test_observability_network_unreachable_sets_tracing_false(monkeypatch):
    monkeypatch.setenv("DISABLE_PHOENIX", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_pt_fake")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    with patch("app.core.observability.governance.AdaptiveSampler.is_network_reachable", return_value=False):
        obs = ObservabilityService()

    assert obs._langsmith_tracer is None
    assert obs._langsmith_client is None
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"


def test_observability_configure_run_immutable_and_deduplicated(monkeypatch):
    monkeypatch.setenv("DISABLE_PHOENIX", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)

    obs = ObservabilityService()
    fake_tracer = MagicMock()
    obs._langsmith_tracer = fake_tracer

    caller_callbacks = [fake_tracer]
    caller_metadata = {"custom": "keep"}
    base_cfg = {"callbacks": caller_callbacks, "metadata": caller_metadata}

    cfg1 = obs.configure_run("PLANNER", "sess-1", base_config=base_cfg)
    assert len(cfg1["callbacks"]) == 1
    assert cfg1["callbacks"] is not caller_callbacks
    assert cfg1["metadata"]["custom"] == "keep"
    assert cfg1["metadata"]["node"] == "PLANNER"
    assert "node" not in caller_metadata


def test_observability_shutdown_flushes_langsmith(monkeypatch):
    monkeypatch.setenv("DISABLE_PHOENIX", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)

    obs = ObservabilityService()
    mock_tracer = MagicMock()
    obs._langsmith_tracer = mock_tracer
    obs.shutdown()
    mock_tracer.wait_for_futures.assert_called_once()

    obs2 = ObservabilityService()
    mock_client = MagicMock()
    obs2._langsmith_client = mock_client
    obs2.shutdown()
    mock_client.flush.assert_called_once()


@pytest.mark.asyncio
async def test_endpoint_ping_probe_disables_langsmith_tracing():
    from langsmith.run_helpers import get_tracing_context
    from app.infra.endpoint_ping_probe import EndpointPingProbe

    observed_enabled = []

    class _MockOpenAI:
        def __init__(self, **kwargs):
            pass

        async def ainvoke(self, messages, **kwargs):
            observed_enabled.append(get_tracing_context().get("enabled"))
            return SimpleNamespace(content="pong")

    ep = SimpleNamespace(provider="openai", model_name="gpt-4o-mini")
    factory = MagicMock()
    factory.resolve_credentials.return_value = ("sk-fake", "https://example.com/v1")

    with patch("langchain_openai.ChatOpenAI", _MockOpenAI):
        ok = await EndpointPingProbe(factory=factory).ping_endpoint("ep-1", ep)

    assert ok is True
    assert observed_enabled == [False]
