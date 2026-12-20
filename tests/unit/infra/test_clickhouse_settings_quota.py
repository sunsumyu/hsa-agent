"""Offline unit tests for unified ClickHouse readonly & quota settings."""

from __future__ import annotations

from domains.hsa.infra.db_conn import build_clickhouse_settings


def test_default_clickhouse_settings_enforce_readonly_and_quotas(monkeypatch):
    monkeypatch.delenv("CLICKHOUSE_MAX_EXECUTION_TIME", raising=False)
    monkeypatch.delenv("CLICKHOUSE_MAX_MEMORY_USAGE", raising=False)
    monkeypatch.delenv("CLICKHOUSE_MAX_ROWS_TO_READ", raising=False)

    settings = build_clickhouse_settings(1)
    assert settings["readonly"] == 1
    assert settings["max_execution_time"] == 45
    assert settings["max_memory_usage"] == 2 * 1024 * 1024 * 1024
    assert settings["max_rows_to_read"] == 50_000_000


def test_clickhouse_settings_respect_env_overrides(monkeypatch):
    monkeypatch.setenv("CLICKHOUSE_MAX_EXECUTION_TIME", "15")
    monkeypatch.setenv("CLICKHOUSE_MAX_MEMORY_USAGE", "536870912")
    monkeypatch.setenv("CLICKHOUSE_MAX_ROWS_TO_READ", "1000000")

    settings = build_clickhouse_settings(0)
    assert settings["readonly"] == 0
    assert settings["max_execution_time"] == 15
    assert settings["max_memory_usage"] == 536870912
    assert settings["max_rows_to_read"] == 1_000_000
