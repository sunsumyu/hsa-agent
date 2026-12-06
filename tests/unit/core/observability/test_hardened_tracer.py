# tests/unit/core/observability/test_hardened_tracer.py
import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone
from app.core.observability.hardened_tracer import HardenedTracer
from app.core.observability.governance import AdaptiveSampler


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
    sampler = AdaptiveSampler(sample_rate=0.0)  # 0 采样率且无错误
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)

    mock_run = MagicMock()
    mock_run.error = None
    mock_run.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    mock_run.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    mock_run.tags = ["normal"]

    with patch.object(HardenedTracer, "_send_to_backend") as mock_send:
        tracer._persist_run(mock_run)
        assert not mock_send.called  # 未采样的请求直接丢弃，不发生网络调用


def test_hardened_tracer_default_sampler_and_error_sampling():
    # 测试默认初始化 sampler 以及 error 强采样
    mock_client = MagicMock()
    tracer = HardenedTracer(project_name="test-project", client=mock_client)
    assert isinstance(tracer.sampler, AdaptiveSampler)

    mock_run = MagicMock()
    mock_run.error = "RuntimeError: Database timeout"
    mock_run.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    mock_run.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    mock_run.tags = []
    mock_run.inputs = {"secret": "supersecretpassword"}
    mock_run.outputs = None

    with patch.object(HardenedTracer, "_send_to_backend") as mock_send:
        tracer._persist_run(mock_run)
        assert mock_send.called
        assert mock_run.inputs["secret"] == "[REDACTED]"


def test_hardened_tracer_send_to_backend_delegates_to_super():
    mock_client = MagicMock()
    tracer = HardenedTracer(project_name="test-project", client=mock_client)
    mock_run = MagicMock()

    with patch("langchain_core.tracers.LangChainTracer._persist_run") as mock_super_persist:
        tracer._send_to_backend(mock_run)
        mock_super_persist.assert_called_once_with(mock_run)


def test_hardened_tracer_streaming_mode_sanitizes_real_upload_hooks():
    """sample_rate=1.0 时在 _persist_run_single 和 _update_run_single 中实时脱敏后转发"""
    mock_client = MagicMock()
    sampler = AdaptiveSampler(sample_rate=1.0)
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)

    run = MagicMock()
    run.id = "run-stream-1"
    run.extra = {}
    run.inputs = {"query": "身份证 110101199003072345", "api_key": "sk-secret"}
    run.outputs = {"answer": "手机号 13800138000"}
    run.error = "token error 13912345678"

    with patch("langchain_core.tracers.LangChainTracer._persist_run_single") as mock_post, \
         patch("langchain_core.tracers.LangChainTracer._update_run_single") as mock_patch:
        tracer._persist_run_single(run)
        assert mock_post.called
        assert "110101199003072345" not in str(run.inputs)
        assert run.inputs["api_key"] == "[REDACTED]"

        tracer._update_run_single(run)
        assert mock_patch.called
        assert "13800138000" not in str(run.outputs)
        assert "13912345678" not in run.error


def test_hardened_tracer_deferred_tail_sampling_drops_normal_and_posts_error_tree():
    """sample_rate=0.0 时先延迟上报；正常链路零请求，子链报错则在根节点完成时整树脱敏补报"""
    mock_client = MagicMock()
    sampler = AdaptiveSampler(sample_rate=0.0, slow_threshold=8.0)
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)

    normal_root = MagicMock()
    normal_root.id = "root-normal"
    normal_root.extra = {}
    normal_root.error = None
    normal_root.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    normal_root.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    normal_root.tags = []
    normal_root.child_runs = []
    normal_root.inputs = {"q": "ok"}
    normal_root.outputs = {"a": "ok"}

    with patch("langchain_core.tracers.LangChainTracer._persist_run_single") as mock_post, \
         patch("langchain_core.tracers.LangChainTracer._update_run_single") as mock_patch, \
         patch("langchain_core.tracers.LangChainTracer._persist_run"):
        tracer._persist_run_single(normal_root)
        tracer._update_run_single(normal_root)
        tracer._persist_run(normal_root)
        assert not mock_post.called
        assert not mock_patch.called
        assert "root-normal" not in tracer._deferred_run_ids

    err_child = MagicMock()
    err_child.id = "child-err"
    err_child.extra = {}
    err_child.error = "ValueError: 13800138000"
    err_child.tags = []
    err_child.child_runs = []
    err_child.inputs = {"id_card": "110101199003072345"}
    err_child.outputs = None

    err_root = MagicMock()
    err_root.id = "root-err"
    err_root.extra = {}
    err_root.error = None
    err_root.start_time = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
    err_root.end_time = datetime(2026, 11, 2, 12, 0, 1, tzinfo=timezone.utc)
    err_root.tags = []
    err_root.child_runs = [err_child]
    err_root.inputs = {"q": "13912345678"}
    err_root.outputs = {"a": "done"}

    posted_ids = []
    with patch(
        "langchain_core.tracers.LangChainTracer._persist_run_single",
        side_effect=lambda *args: posted_ids.append(args[-1].id),
    ), patch("langchain_core.tracers.LangChainTracer._persist_run"):
        tracer._persist_run_single(err_root)
        tracer._persist_run_single(err_child)
        tracer._update_run_single(err_child)
        tracer._update_run_single(err_root)
        assert posted_ids == []  # 延迟阶段尚未发网络请求
        tracer._persist_run(err_root)
        assert posted_ids == ["root-err", "child-err"]
        assert "13912345678" not in str(err_root.inputs)
        assert "110101199003072345" not in str(err_child.inputs)
        assert "13800138000" not in err_child.error


def test_hardened_tracer_copy_preserves_sampler():
    mock_client = MagicMock()
    sampler = AdaptiveSampler(sample_rate=0.25, slow_threshold=3.0)
    tracer = HardenedTracer(project_name="test-project", client=mock_client, sampler=sampler)
    cloned = tracer.copy_with_metadata_defaults(metadata={"node": "PLANNER"}, tags=["audit"])
    assert isinstance(cloned, HardenedTracer)
    assert cloned.sampler is sampler
    assert cloned._deferred_run_ids is tracer._deferred_run_ids
