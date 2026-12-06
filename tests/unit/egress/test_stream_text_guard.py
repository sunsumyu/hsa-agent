"""[出口门禁守卫] 有状态流式文本守卫：任意切分下的输出恒等于整文过滤，未完成片段不下发。"""

import random

import pytest

from app.skills.security.protocol_filter import StreamTextGuard, sanitize_answer_text

TEXT = (
    "Physically: fqz_fymx_test has hil_cnt, med_type, setl_time (needs conversion). "
    "fund_pay_sumamt 明细来自 fqz_gz_jz。SELECT psn_no FROM fqz_fymx_test 结束；"
    "<thinking>draft with cnt_det_item_fee_sumamt_fix</thinking> 之后是正文。"
    "库内明细表未保存诊断字段，故以药品目录替代。"
    "[execute_sql] Result: SELECT * FROM t_audit_task WHERE 1=1"
)
IDENTIFIERS = ("fqz_fymx_test", "med_type", "setl_time", "fund_pay_sumamt", "psn_no", "t_audit_task", "SELECT", "FROM")
_STRICT = lambda text: sanitize_answer_text(text, drop_tech_meta_sentences=True)


def _splits(text, seed, max_pieces=60):
    rng = random.Random(seed)
    cuts = sorted(rng.sample(range(1, len(text)), min(max_pieces, len(text) - 1)))
    return [text[i:j] for i, j in zip([0] + cuts, cuts + [len(text)])]


def _stream(pieces, sanitizer=sanitize_answer_text):
    guard = StreamTextGuard(sanitizer)
    return "".join(guard.feed(piece) for piece in pieces) + guard.flush(), guard


@pytest.mark.parametrize("seed", range(60))
def test_any_split_equals_whole_text_filtering(seed):
    """逐片调用 sanitize 的缺陷在此不可能复现：守卫只在安全切点上放行。"""
    streamed, guard = _stream(_splits(TEXT, seed))
    assert streamed == sanitize_answer_text(TEXT)
    assert guard.pending == ""


@pytest.mark.parametrize("seed", range(20))
def test_no_identifier_survives_any_split_with_sentence_stripping(seed):
    streamed, _ = _stream(_splits(TEXT, seed), _STRICT)
    for identifier in IDENTIFIERS:
        assert identifier not in streamed
    assert "<thinking>" not in streamed and "Result:" not in streamed
    # 句子剥离档位在切点处只可能差空白，内容与整文过滤一致
    assert "".join(streamed.split()) == "".join(_STRICT(TEXT).split())


def test_character_by_character_feeding_matches_whole_text():
    streamed, _ = _stream(list(TEXT))
    assert streamed == sanitize_answer_text(TEXT)


def test_truncated_stream_never_releases_partial_identifier():
    guard = StreamTextGuard()
    assert guard.feed("结论：涉及 med_") == ""
    assert guard.pending == "结论：涉及 med_"
    assert guard.feed("type") == ""            # 仍无句末，继续持有
    released = guard.flush()
    assert "med_type" not in released and "【业务稽核维度】" in released


def test_unterminated_tag_block_is_held_until_closed_or_flushed():
    guard = StreamTextGuard()
    assert guard.feed("正文。<thinking>secret draft with fqz_fymx_test") == "正文。"
    assert guard.pending.startswith("<thinking>")
    assert guard.feed(" more") == ""
    assert guard.flush() == ""                 # 闭合后整块被剥离


def test_overlong_text_without_terminators_falls_back_to_word_boundary():
    long_text = ("word " * 600 + "fqz_fymx_test " + "tail " * 600).strip()
    assert len(long_text) > StreamTextGuard.MAX_UNIT_CHARS
    streamed, guard = _stream([long_text])
    assert streamed == sanitize_answer_text(long_text)
    assert "fqz_fymx_test" not in streamed and guard.pending == ""
