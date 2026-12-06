"""[出口门禁守卫] 泄露样本库：把真实事故样本回放整条审计流，任何切分方式下普通用户输出零命中。"""

import random
import re

import pytest

INTERNAL_MARKERS = (
    "Physically:", "Approach:", "Thresholds user didn't give", "zzz_shadow_draft",
    "zzz_private_text_of_unregistered_node", "33010219900101001X",
    "SELECT", "[[[SCHEMA", "[[[SQL", "[[[MOVE", "[[[RESOURCE", "[[[ENGINE", "[[[VERSION", ":::thought", ":::sql_trace",
    "event: thought", "event: resource", "event: engine", "event: action",
)
REPORT = (
    "核查结论：共 10 名参保人涉及异常购药，数据取自 fqz_fymx_test 与 fqz_gz_jz，SELECT 合计 12 人。"
    "库内明细表未保存诊断字段，故以药品目录替代。"
)
BUSINESS_SENTENCE = "核查结论：共 10 名参保人涉及异常购药"


def _random_split(text, seed, max_pieces=24):
    rng = random.Random(seed)
    cuts = sorted(rng.sample(range(1, len(text)), min(max_pieces, len(text) - 1)))
    return [text[i:j] for i, j in zip([0] + cuts, cuts + [len(text)])]


def _forbidden(corpus):
    return tuple(corpus.identifiers) + INTERNAL_MARKERS


@pytest.mark.parametrize("stream_format", ["legacy", "sse"])
@pytest.mark.parametrize("headers", [{}, {"X-User-Role": "admin"}, {"X-User-Role": "super_admin"}])
@pytest.mark.parametrize("seed", [1, 7, 42])
async def test_end_user_output_has_zero_leaks_under_any_chunk_split(run_audit_stream, corpus, stream_format, headers, seed):
    run = await run_audit_stream(corpus.events(_random_split(REPORT, seed)), headers=headers, stream_format=stream_format)
    assert run.text, "普通用户必须能收到阶段状态与报告"
    for forbidden in _forbidden(corpus):
        assert forbidden not in run.text, f"普通用户输出中出现内部内容: {forbidden}"
    assert BUSINESS_SENTENCE in run.text          # 业务结论本体保留
    assert "库内明细表" not in run.text             # 泄露库表元语的整句被剔除
    if stream_format == "sse":
        assert set(re.findall(r"^event: (\w+)$", run.text, flags=re.MULTILINE)) == {"status", "message", "session_title", "done"}
    for forbidden in _forbidden(corpus):
        assert all(forbidden not in persisted for persisted in run.saved), "落盘历史同样不得含内部内容"


async def test_identifiers_split_across_stream_chunks_cannot_escape(run_audit_stream, corpus):
    """原始缺陷：med_ 与 type 分属两个流式片段，逐片正则两段都不命中，拼起来即原文。"""
    pieces = ["核查结论：涉及 med_", "type 与 setl", "_time 字段，fq", "z_fymx", "_test 表；SELECT 共 10 人。"]
    reasoning = ["Physically: fq", "z_fymx", "_test has med_", "type, setl", "_time"]
    for stream_format in ("legacy", "sse"):
        run = await run_audit_stream(
            corpus.events(pieces, reasoning_pieces=reasoning), headers={"X-User-Role": "admin"}, stream_format=stream_format
        )
        for identifier in ("med_type", "setl_time", "fqz_fymx_test", "SELECT"):
            assert identifier not in run.text
        assert len(run.saved) == 1 and "【业务稽核维度】" in run.saved[0]
        delivered = run.saved[0]
        if stream_format == "legacy":
            assert run.text.endswith(delivered)
        else:  # 强类型 SSE 的纯文本载荷按原文写入 data 行
            assert f"data: {delivered}" in run.text


@pytest.mark.parametrize("stream_format", ["legacy", "sse"])
@pytest.mark.parametrize("admin_via", ["loopback", "token"])
async def test_admin_debug_view_is_complete_and_history_is_audience_independent(run_audit_stream, corpus, stream_format, admin_via):
    admin_kwargs = {"client_host": "127.0.0.1"} if admin_via == "loopback" else {
        "admin_token": "t0k", "headers": {"Authorization": "Bearer t0k"},
    }
    admin = await run_audit_stream(corpus.events([REPORT]), stream_format=stream_format, **admin_kwargs)
    user = await run_audit_stream(corpus.events([REPORT]), stream_format=stream_format, headers={"X-User-Role": "admin"})

    assert "fqz_fymx_test" in admin.text      # 管理员可在思维链 / 工具帧中看到原始信息
    assert "fqz_fymx_test" not in user.text
    if stream_format == "legacy":
        assert "[[[ENGINE:deepseek-chat]]]" in admin.text and ":::sql_trace" in admin.text and "[[[RESOURCE:" in admin.text
        assert "[[[ENGINE" not in user.text and ":::sql_trace" not in user.text and "[[[RESOURCE:" not in user.text
    else:
        assert set(re.findall(r"^event: (\w+)$", admin.text, flags=re.MULTILINE)) == {
            "engine", "version", "status", "thought", "resource", "action", "message", "session_title", "done",
        }
    # 历史落盘与受众无关：管理员专属内容（思维链、工具帧、遥测）永不进入历史
    assert len(admin.saved) == 1 and admin.saved == user.saved
    for forbidden in tuple(corpus.identifiers) + ("SELECT", "库内明细表"):
        assert forbidden not in admin.saved[0]
    assert BUSINESS_SENTENCE in admin.saved[0]


@pytest.mark.parametrize("stream_format", ["legacy", "sse"])
async def test_stream_failure_hides_raw_error_detail(run_audit_stream, corpus, stream_format):
    run = await run_audit_stream(
        RuntimeError("ClickHouse connection refused 10.0.0.5:8123 while scanning fqz_fymx_test"),
        headers={"X-User-Role": "admin"},
        stream_format=stream_format,
    )
    assert "当前智能稽核服务暂时不可用" in run.text
    assert "10.0.0.5" not in run.text and "fqz_fymx_test" not in run.text and "ClickHouse" not in run.text
    if stream_format == "sse":
        assert "event: error" in run.text and "event: done" in run.text


@pytest.mark.parametrize("stream_format", ["legacy", "sse"])
async def test_in_flight_rejection_carries_no_engine_identity(run_audit_stream, corpus, stream_format):
    run = await run_audit_stream(corpus.events([REPORT]), lock_acquired=False, stream_format=stream_format)
    assert "正在处理上一轮审计推演" in run.text
    assert "[[[ENGINE" not in run.text and "event: engine" not in run.text
    assert "event: thought" not in run.text
