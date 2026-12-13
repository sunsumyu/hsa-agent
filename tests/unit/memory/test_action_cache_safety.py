"""验证 ActionCacheManager 的三大防污染护栏：时间槽位隔离、租户隔离、Embedding 模型一致性。"""

from pathlib import Path
from app.core.memory.action_cache import ActionCacheManager


class _FakeEmbedEngine:
    def __init__(self, model_name: str, vec: list[float]):
        self.model_name = model_name
        self._vec = vec

    def embed_query(self, text: str) -> list[float]:
        return list(self._vec)


def test_l2_blocks_cross_year_sql_mismatch(tmp_path: Path):
    mgr = ActionCacheManager(cache_file=str(tmp_path / "cache.json"))
    mgr._engine = _FakeEmbedEngine("BAAI/bge-small-zh-v1.5", [1.0, 0.0, 0.0])

    # 缓存里写死了 2024 年时间范围
    ok = mgr.save(
        question="审计男性参保人发生女性专属妇科用药违规情况",
        sql="SELECT psn_no FROM fqz_fymx_test WHERE setl_time >= '2024-01-01' AND setl_time <= '2024-12-31'",
    )
    assert ok is True

    # 询问 2025 年同义问题时，即使向量相似度为 1.0 也必须拦截
    assert mgr.search("排查2025年男性妇科用药违规情况", threshold=0.85) is None
    # 询问 2024 年时则允许命中（同时间窗）
    hit = mgr.search("排查2024年男性妇科用药违规情况", threshold=0.85)
    assert hit is not None


def test_l2_blocks_different_embedding_model_same_dim(tmp_path: Path):
    mgr = ActionCacheManager(cache_file=str(tmp_path / "cache.json"))
    mgr._engine = _FakeEmbedEngine("model-a", [1.0, 0.0])
    mgr.save(question="查询门诊超量开药", sql="SELECT * FROM fqz_fymx_test")

    # 同维度 (2维) 但切换了不同 Embedding 模型 -> 禁止混算相似度
    mgr._engine = _FakeEmbedEngine("model-b", [1.0, 0.0])
    assert mgr.search("排查门诊开药超量", threshold=0.85) is None


def test_tenant_isolation_across_tiers(tmp_path: Path):
    mgr = ActionCacheManager(cache_file=str(tmp_path / "cache.json"))
    mgr._engine = _FakeEmbedEngine("BAAI/bge-small-zh-v1.5", [0.8, 0.6])

    mgr.save(question="统计重复住院记录", sql="SELECT 1 FROM fqz_fymx_test", tenant_id="tenant_a")

    # 同租户可命中精确/语义
    assert mgr.search("统计重复住院记录", tenant_id="tenant_a") is not None
    # 其他租户不可串用
    assert mgr.search("统计重复住院记录", tenant_id="tenant_b") is None
    assert mgr.search("排查重复住院记录", tenant_id="tenant_b") is None
