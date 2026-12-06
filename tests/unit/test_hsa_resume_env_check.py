"""Unit tests for pre-resume temp_table environment check in HSA stream coordinator."""

import pytest

from domains.hsa.api.hsa_stream_coordinator import _is_temp_table_alive


class _FakeCHClient:
    def __init__(self, rows):
        self._rows = rows
        self.queries = []

    def query(self, sql: str):
        self.queries.append(sql)
        return self._rows


@pytest.mark.unit
def test_is_temp_table_alive_checks_exists_table():
    alive_client = _FakeCHClient([{"result": 1}])
    assert _is_temp_table_alive("fqz_temp_abc123", client_getter=lambda: alive_client) is True
    assert alive_client.queries == ["EXISTS TABLE fqz_temp_abc123"]

    dead_client = _FakeCHClient([{"result": 0}])
    assert _is_temp_table_alive("fqz_temp_expired", client_getter=lambda: dead_client) is False


@pytest.mark.unit
def test_is_temp_table_alive_rejects_unsafe_identifier():
    assert _is_temp_table_alive("fqz_temp_a; DROP TABLE x") is False
