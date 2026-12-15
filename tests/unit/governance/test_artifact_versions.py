"""Unit tests for ArtifactVersionRegistry with SHA-256 integrity and rollback."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from app.core.governance.artifact_versions import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactVersionRecord,
    ArtifactVersionRegistry,
    get_artifact_registry,
)
from app.core.governance.policy_engine import PolicyEngine, PolicyValidationError


def _minimal_policy_yaml(version: str = "1.0", require_jwt: bool = False) -> str:
    payload = {
        "version": version,
        "auth": {
            "jwt_algorithm": "HS256",
            "require_jwt": require_jwt,
            "allow_loopback_dev": True,
        },
        "roles": {
            "admin": {
                "read_scope": ["*"],
                "write_scope": ["*"],
                "allowed_tools": ["*"],
            }
        },
    }
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def test_save_snapshot_persists_files_and_parent_chain_for_all_types(tmp_path: Path) -> None:
    registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots", max_versions_per_artifact=10)

    p1 = registry.save_snapshot(
        artifact_type="governance_policy",
        artifact_id="default",
        content=_minimal_policy_yaml("1.0"),
        created_by="admin_1",
        reason="initial_policy",
    )
    p2 = registry.save_snapshot(
        artifact_type="governance_policy",
        artifact_id="default",
        content=_minimal_policy_yaml("1.1"),
        created_by="admin_2",
        reason="bump_version",
    )

    assert isinstance(p1, ArtifactVersionRecord)
    assert p1.parent_version_id is None
    assert p2.parent_version_id == p1.version_id
    assert Path(p1.snapshot_path).is_file()
    assert Path(p2.snapshot_path).is_file()
    assert p1.sha256 == hashlib.sha256(Path(p1.snapshot_path).read_bytes()).hexdigest()
    assert p2.sha256 == hashlib.sha256(Path(p2.snapshot_path).read_bytes()).hexdigest()

    prompt_rec = registry.save_snapshot(
        artifact_type="prompt",
        artifact_id="sql_generator",
        content="You are an HSA SQL auditor.",
        created_by="ops",
        reason="prompt_update",
    )
    assert prompt_rec.artifact_type == "prompt"
    assert Path(prompt_rec.snapshot_path).is_file()

    mem_batch = [{"case_id": "c1", "sql": "SELECT 1"}, {"case_id": "c2", "sql": "SELECT 2"}]
    mem_rec = registry.save_snapshot(
        artifact_type="experience_memory",
        artifact_id="batch_001",
        content=mem_batch,
        created_by="system",
        reason="nightly_checkpoint",
    )
    assert mem_rec.artifact_type == "experience_memory"
    assert Path(mem_rec.snapshot_path).is_file()


def test_list_versions_returns_newest_first(tmp_path: Path) -> None:
    registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")

    v1 = registry.save_snapshot("prompt", "audit_plan", "v1 text", "alice", "init")
    v2 = registry.save_snapshot("prompt", "audit_plan", "v2 text", "alice", "second")
    v3 = registry.save_snapshot("prompt", "audit_plan", "v3 text", "bob", "third")

    versions = registry.list_versions("prompt", "audit_plan")
    assert [v.version_id for v in versions] == [v3.version_id, v2.version_id, v1.version_id]
    assert versions[0].parent_version_id == v2.version_id
    assert versions[1].parent_version_id == v1.version_id
    assert versions[2].parent_version_id is None


def test_load_snapshot_for_rollback_verifies_sha256_and_detects_tampering(tmp_path: Path) -> None:
    registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")
    batch = [{"id": "exp-1", "score": 0.95}]
    rec = registry.save_snapshot("experience_memory", "mem_batch", batch, "admin", "checkpoint")

    loaded = registry.load_snapshot_for_rollback("experience_memory", "mem_batch", rec.version_id)
    assert loaded == batch

    # Tamper with snapshot file on disk
    snapshot_file = Path(rec.snapshot_path)
    snapshot_file.write_text(snapshot_file.read_text(encoding="utf-8") + " ", encoding="utf-8")

    with pytest.raises(ArtifactIntegrityError):
        registry.load_snapshot_for_rollback("experience_memory", "mem_batch", rec.version_id)

    with pytest.raises(ArtifactNotFoundError):
        registry.load_snapshot_for_rollback("experience_memory", "mem_batch", "nonexistent_v99")


def test_rollback_governance_policy_validates_writes_atomically_and_reloads_engine(tmp_path: Path) -> None:
    policy_path = tmp_path / "governance_policy.yaml"
    policy_path.write_text(_minimal_policy_yaml("1.0", require_jwt=False), encoding="utf-8")
    engine = PolicyEngine(policy_path)
    registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")

    v1 = registry.save_snapshot(
        "governance_policy",
        "default",
        _minimal_policy_yaml("1.0", require_jwt=False),
        "admin",
        "baseline",
    )

    # Update live policy to 2.0
    policy_path.write_text(_minimal_policy_yaml("2.0", require_jwt=True), encoding="utf-8")
    engine.reload(policy_path)
    assert engine.policy.version == "2.0"
    assert engine.policy.auth.require_jwt is True

    # Rollback to v1
    reloaded = registry.rollback_governance_policy(
        target_version=v1.version_id,
        policy_path=policy_path,
        engine=engine,
    )
    assert reloaded.version == "1.0"
    assert reloaded.auth.require_jwt is False
    assert engine.policy.version == "1.0"
    assert "version: '1.0'" in policy_path.read_text(encoding="utf-8") or 'version: "1.0"' in policy_path.read_text(encoding="utf-8") or "version: 1.0" in policy_path.read_text(encoding="utf-8")

    # Invalid policy snapshot must fail validation without overwriting live policy_path
    bad_v = registry.save_snapshot(
        "governance_policy",
        "default",
        "roles: invalid_not_a_dict\n",
        "admin",
        "corrupted_yaml",
    )
    with pytest.raises(PolicyValidationError):
        registry.rollback_governance_policy(
            target_version=bad_v.version_id,
            policy_path=policy_path,
            engine=engine,
        )
    assert engine.policy.version == "1.0"


def test_pruning_removes_oldest_versions_beyond_max_versions(tmp_path: Path) -> None:
    registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots", max_versions_per_artifact=3)

    records = [
        registry.save_snapshot("prompt", "p1", f"content_{i}", "admin", f"rev_{i}")
        for i in range(5)
    ]

    remaining = registry.list_versions("prompt", "p1")
    assert [r.version_id for r in remaining] == [
        records[4].version_id,
        records[3].version_id,
        records[2].version_id,
    ]
    assert not Path(records[0].snapshot_path).exists()
    assert not Path(records[1].snapshot_path).exists()
    assert Path(records[2].snapshot_path).exists()


def test_get_artifact_registry_returns_singleton() -> None:
    assert get_artifact_registry() is get_artifact_registry()
