"""
app/protocol_filter.py
======================
[V4.6.0] 协议拦截器 + 数据脱敏，从 main.py 提取为独立模块。

- ProtocolInterceptor: 流式状态机，吞噬 [[[...]]] / ⟦...⟧ 标签，防止内部协议泄露给前端
- sanitize(): 物理级数据脱敏，屏蔽表名、字段名、SQL 关键字等技术底噪
"""

import re
from typing import Callable, List, Optional
from loguru import logger


class ProtocolInterceptor:
    """流式状态机拦截器：逐字符处理流式片段，吞噬内部协议标签。"""

    # 允许泄露给前端的安全标签白名单
    ALLOWED_TAGS = ("STATUS", "AUDIT_REPORT_V2", "END_REPORT")

    def __init__(self, max_buffer_size: int = 1024 * 1024 * 2):
        self.buffer = ""
        self.is_inside_tag = False
        self.max_buffer_size = max_buffer_size  # [V90.6] 2MB 熔断阈值（审计报告可能很大）

    def process_chunk(self, chunk: str) -> List[str]:
        """
        处理流式片段，返回需要 yield 给前端的文本片段。
        所有 ⟦...⟧ 或 [[[...]]] 结构均由拦截器物理吞噬。
        """
        if not chunk:
            return []

        results = []
        for char in chunk:
            self.buffer += char

            # 状态切换检测：进入标签
            if not self.is_inside_tag and self.buffer.endswith("[[["):
                tag_start_idx = len(self.buffer) - 3
                text_before = self.buffer[:tag_start_idx]
                if text_before:
                    results.append(text_before)

                self.buffer = "[[["
                self.is_inside_tag = True
                continue

            # 状态切换检测：退出标签
            if self.is_inside_tag and self.buffer.endswith("]]]"):
                # [V15.5] 只有特定标签允许泄露给前端，其余全部内部消化
                if any(tag in self.buffer for tag in self.ALLOWED_TAGS):
                    results.append(self.buffer)

                self.buffer = ""
                self.is_inside_tag = False
                continue

            # 熔断保护：防止模型产生幻觉导致 buffer 过大
            if len(self.buffer) > self.max_buffer_size:
                # [V90.6] 智能清罐：如果是合法标签的超长内容，释放给前端而不是丢弃
                if self.is_inside_tag and any(tag in self.buffer[:512] for tag in self.ALLOWED_TAGS):
                    logger.warning(f"⚠️ [协议软熔断] 合法标签内容过大 ({len(self.buffer)} 字节)，强制释放并续流。")
                    results.append(self.buffer + "]]]")  # 主动闭合标签
                else:
                    logger.error(f"!!! [协议熔断] 拦截器缓冲区溢出 ({len(self.buffer)} 字节)，可能发生逻辑死循环。强制清罐。")
                    results.append("\n[系统警告]: 核心审计引擎推演异常过载，已进行物理熔断。")
                self.buffer = ""
                self.is_inside_tag = False

        # 如果当前不在标签内，且 buffer 中积压了文本，则安全输出
        if not self.is_inside_tag and self.buffer:
            if not self.buffer.startswith("["):
                results.append(self.buffer)
                self.buffer = ""
            elif len(self.buffer) > 3 and not self.buffer.startswith("[[["):
                results.append(self.buffer)
                self.buffer = ""

        return results

    def flush(self) -> str:
        """最后时刻强制清出 buffer 中的剩余普通文本"""
        if not self.is_inside_tag:
            res = self.buffer
            self.buffer = ""
            return res
        return ""


# ──────────────────────────────────────────────────────────────
# 脱敏正则模式 (编译一次，复用)
# ──────────────────────────────────────────────────────────────

_LEAK_PATTERNS = [
    # [V15.5] 豁免名单：允许 AUDIT_REPORT_V2 和 END_REPORT 通过拦截器
    r'\[\[\[(?!AUDIT_REPORT_V2|END_REPORT|STATUS|MOVE|LOGIC|SCHEMA|SQL|RESOURCE|THOUGHT|CHECKPOINT|VERSION).*?\]\]\]',
    r'⟦.*?⟧',
    r'<thought>.*?</thought>',
    r'<thinking>.*?</thinking>',
    # [V16.2] UI 标签白名单保护：严禁过滤以下核心渲染组件标签
    r'<(?!StatGrid|ViolationCard|Stat|/StatGrid|/ViolationCard|/Stat)[a-zA-Z0-9_\s="/]+>',
    r'\[thought\].*?\[/thought\]',
    r'\[[a-zA-Z0-9_]+\] Result:.*',  # 拦截 "[execute_sql] Result:..."
    r'<\[.*?\][rtw]?>',  # 拦截类似图像中出现的标签格式 <[维度]r>
    r'Wait, (I should|let me).*?',  # 拦截模型"OS自言自语"
    r'I will now.*?',  # 拦截模型工具调用意图
    r'Tables involved:.*?',
    r'\[FastRoute\][^\n]*',  # [V90.1] 内部路由决策标记不应泄露到最终报告
    r'\[CONT(?:INUE)?\][^\n]*',  # 内部流转指令
    r'\[GraphRoute\][^\n]*',  # 图路由内部标记
]

_MASK_PATTERNS = [
    r'\bfqz_[a-zA-Z0-9_]+\b',
    r'\bt_audit_[a-zA-Z0-9_]+\b',
    r'\bmedins_[a-zA-Z0-9_]+\b',
    r'\b[a-z]{2,}_[a-z_]{2,}\b',  # 下划线代码字段
    r'\bpsn_(no|id|name)\b',
    r'\bsetl_id\b',
]

_SQL_KEYWORD_PATTERN = r'\b(SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|GROUP BY|ORDER BY|LIMIT|OFFSET)\b'

# 预编译正则
_COMPILED_LEAK = [re.compile(p, re.DOTALL | re.IGNORECASE) for p in _LEAK_PATTERNS]
_COMPILED_MASK = [re.compile(p, re.IGNORECASE) for p in _MASK_PATTERNS]
_COMPILED_SQL = re.compile(_SQL_KEYWORD_PATTERN, re.IGNORECASE)


_TECH_META_SENTENCE_RE = re.compile(
    r"[^。；;\n]*"
    r"(?:"
    r"(?:库内|数据库中|当前表|明细表|主表)[^。；;\n]*(?:未保存|缺失|缺少|没有|不含)[^。；;\n]*字段"
    r"|[^。；;\n]*(?:字段名|物理字段|物理表|数据表名|数据库字段|列名|主键|外键|索引|向量库|智能稽核规则链|最小核算单元)"
    r"|[^。；;\n]*口径以[^。；;\n]*(?:字段|列)[^。；;\n]*替代"
    r"|[^。；;\n]*(?:HSA\s*后端|阈值敏感度未做实际模拟)"
    r")"
    r"[^。；;\n]*[。；;]?",
    re.IGNORECASE,
)

_TECH_SECTION_BLOCK_RE = re.compile(
    r"(?:\n|^)###\s*🛡️\s*判定口径透明化[\s\S]*?(?=\n##|\Z)"
    r"|(?:\n|^)\d+\.\s*\*\*【技术侧】[\s\S]*?(?=\n\d+\.|\n##|\Z)",
    re.IGNORECASE,
)


def strip_technical_meta_sentences(text: str) -> str:
    """单点出口语义门禁：剔除泄露数据库字段、表结构或字段缺失替代原因的纯中文句子。"""
    if not text:
        return ""
    cleaned, hits = _TECH_META_SENTENCE_RE.subn("", text)
    if hits > 0:
        logger.warning(
            f"🛡️ [OutputSentinel] 出口语义门禁剔除 {hits} 处泄露库表/字段元语的句子。"
        )
    return re.sub(r"\s{2,}", " ", cleaned).strip()


_THOUGHT_TECH_STACK_PATTERNS = (
    (re.compile(r"\bclickhouse\b", re.IGNORECASE), "数据引擎"),
    (re.compile(r"\bneo4j\b", re.IGNORECASE), "图谱引擎"),
    (re.compile(r"\bmilvus\b", re.IGNORECASE), "知识检索库"),
    (re.compile(r"\blanggraph\b", re.IGNORECASE), "核心推理引擎"),
    (re.compile(r"\bfastapi\b", re.IGNORECASE), "服务框架"),
    (re.compile(r"\bredis\b", re.IGNORECASE), "缓存服务"),
    (re.compile(r"\bcypher\b", re.IGNORECASE), "图查询逻辑"),
    (re.compile(r"\bsql\b", re.IGNORECASE), "查询逻辑"),
)


def sanitize_thought(text: str) -> str:
    """对流式思考过程执行严格脱敏：屏蔽表名/字段名/SQL/底层技术栈名称。"""
    cleaned = sanitize(text)
    if not cleaned:
        return ""
    for pattern, repl in _THOUGHT_TECH_STACK_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def sanitize(
    text: str,
    *,
    leak_patterns: bool = True,
    mask_identifiers: bool = True,
    mask_sql_keywords: bool = True,
) -> str:
    """[V15.5 终极强固脱敏锁] 物理级数据脱敏与技术底噪拦截

    仅适用于完整文本或安全切点上的片段：标识符被切点拆开后两段各自都不命中正则，
    拼起来即原文。流式放行必须经 StreamTextGuard，交付正文必须经 sanitize_answer_text。
    关键字参数用于按交付域选择过滤档位（如法律文书不得改写自然语言中的 from 等词）。
    """
    if not text:
        return ""

    # [V15.5] 容灾：自动将模型误生成的 || 转换为标准换行
    text = text.replace("||", "\n")

    # 1. 拦截所有类似工具调用产生的中间文本格式与特定回声
    if leak_patterns:
        for p in _COMPILED_LEAK:
            text = p.sub('', text)

    # 2. 深度数据脱敏：屏蔽物理表名与技术标识符（出口哨兵统计并告警）
    mask_hits = 0
    if mask_identifiers:
        for p in _COMPILED_MASK:
            text, n = p.subn('【业务稽核维度】', text)
            mask_hits += n

    # 3. 拦截 SQL 关键字
    sql_hits = 0
    if mask_sql_keywords:
        text, sql_hits = _COMPILED_SQL.subn('[审计逻辑]', text)
    if mask_hits > 0 or sql_hits > 0:
        logger.warning(
            f"🛡️ [OutputSentinel] 出口兜底拦截内部技术标识({mask_hits}处)/SQL关键字({sql_hits}处)，请检查上游节点脱敏边界。"
        )

    # [V15.5] 严禁使用全局 strip()，否则会抹除 markdown 的换行符流
    return text


# 流被截断时 [[[... 没有等到 ]]]，整文门禁将未闭合的标签尾部一并剥离
_UNCLOSED_TAG_TAIL_RE = re.compile(r"\[\[\[(?:(?!\]\]\])[\s\S])*$")
# 交付正文内不得出现控制类协议标签（系统帧不经由正文下发），仅保留报告结构标记
_ANSWER_CONTROL_TAG_RE = re.compile(r"\[\[\[(?!(?:AUDIT_REPORT_V2|END_REPORT)\b).*?\]\]\]", re.IGNORECASE | re.DOTALL)
# 流被截断时思考草稿块没有等到结束标签：成对剥离的正则不会命中，从起始标签到文末整段剥离
_UNCLOSED_BLOCK_TAIL_RE = re.compile(
    r"(?:<thinking>|<thought>|\[thought\]|⟦)(?:(?!</thinking>|</thought>|\[/thought\]|⟧)[\s\S])*$",
    re.IGNORECASE,
)
# 报告结构标记：前端据此识别报告起止并切换渲染容器，整文门禁必须原样保留。
# 标识符掩码会把 END_REPORT / AUDIT_REPORT_V2 当成下划线标识符，控制标签剥离又会把掩码后的标签整段清除，
# 故过滤期间以私有区占位符代替，全部过滤结束后还原。
_ANSWER_MARKER_RE = re.compile(r"\[\[\[(AUDIT_REPORT_V2|END_REPORT)\]\]\]", re.IGNORECASE)
_MARKER_TOKENS = {"AUDIT_REPORT_V2": "\ue000", "END_REPORT": "\ue001"}
_CITE_LINK_RE = re.compile(r"\[(?:law|rag|pol)_[a-zA-Z0-9_]+\]\(#cite:(?:law|rag|pol)_[a-zA-Z0-9_]+\)")
# 残留自检：上述过滤后不应再出现的内部标识（出现即说明存在未知形态，兜底掩码）
_RESIDUAL_INTERNAL_RE = re.compile(
    r"\b[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+\b"
    r"|\b(?:SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|GROUP\s+BY|ORDER\s+BY|LIMIT|OFFSET)\b",
    re.IGNORECASE,
)


def _shield_report_markers(text: str) -> str:
    """报告标记 → 占位符；先清掉文本自带的占位符字符，保证还原只还原真正的报告标记。"""
    for token in _MARKER_TOKENS.values():
        text = text.replace(token, "")
    return _ANSWER_MARKER_RE.sub(lambda m: _MARKER_TOKENS[m.group(1).upper()], text)


def _drop_tech_meta_around_markers(shielded: str) -> str:
    """句级剔除以报告标记为硬边界：既不跨越标记匹配，也不吞掉与元语同行的标记。

    只删句子、不重排版面：Markdown 的换行流必须原样保留（标题与段落依赖换行），
    故此处不使用会折叠空白与首尾裁剪的 strip_technical_meta_sentences。
    """
    pieces = re.split("([\ue000\ue001])", shielded)
    cleaned = "".join(
        piece if piece in _MARKER_TOKENS.values() else _TECH_META_SENTENCE_RE.sub("", _TECH_SECTION_BLOCK_RE.sub("", piece))
        for piece in pieces
    )
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)  # 句子被删后残留在行尾的空格
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def sanitize_answer_text(
    text: str,
    *,
    leak_patterns: bool = True,
    mask_identifiers: bool = True,
    mask_sql_keywords: bool = True,
    drop_tech_meta_sentences: bool = False,
) -> str:
    """交付正文整文门禁：只接受完整文本，在完整语义单元上过滤。

    严禁用于任意流式片段；确需流式放行时必须经 StreamTextGuard 在安全切点上调用。
    报告结构标记 ([[[AUDIT_REPORT_V2]]] / [[[END_REPORT]]]) 原样保留。
    """
    if not text:
        return ""
    shielded = _shield_report_markers(text)
    # 先剥离未闭合的尾部：通用的类 HTML 标签拦截会先吃掉 <thinking> 起始标签，使草稿正文失去标记而裸露
    head = _UNCLOSED_TAG_TAIL_RE.sub("", shielded)
    cleaned = sanitize(
        _UNCLOSED_BLOCK_TAIL_RE.sub("", head),
        leak_patterns=leak_patterns,
        mask_identifiers=mask_identifiers,
        mask_sql_keywords=mask_sql_keywords,
    )
    cleaned = _ANSWER_CONTROL_TAG_RE.sub("", cleaned)
    if mask_identifiers and mask_sql_keywords:
        cite_links: List[str] = []
        def _shield_cite(m: re.Match[str]) -> str:
            idx = len(cite_links)
            cite_links.append(m.group(0))
            return f"\ue002{idx}\ue003"

        protected = _CITE_LINK_RE.sub(_shield_cite, cleaned)
        protected, hits = _RESIDUAL_INTERNAL_RE.subn("【业务稽核维度】", protected)
        if hits:
            logger.warning(f"🛡️ [OutputSentinel] 交付正文残留内部标识 {hits} 处，已兜底掩码，请检查上游脱敏边界。")
        cleaned = re.sub(r"\ue002(\d+)\ue003", lambda m: cite_links[int(m.group(1))], protected)
    if drop_tech_meta_sentences:
        cleaned = _drop_tech_meta_around_markers(cleaned)
    # 清理嵌套在 SQL 函数表达式中的脱敏占位符（如 toDateTime(substring(trim(【业务稽核维度】),1,19))）
    for _ in range(3):
        updated = re.sub(r"[a-zA-Z_][a-zA-Z0-9_]*\([^()\n]*【业务稽核维度】[^()\n]*\)", "相关业务字段", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    for marker, token in _MARKER_TOKENS.items():
        cleaned = cleaned.replace(token, f"[[[{marker}]]]")
    return cleaned


class StreamTextGuard:
    """有状态流式文本守卫：只在安全切点（完整语句、已闭合标签块）上做整段过滤。

    直接对任意片段调用 sanitize() 会漏：标识符被切点拆开后两段各自都不命中正则，
    拼起来即原文（med_ + type）。本守卫持有尾部未完成的片段，直到出现安全切点才放行，
    因此「任意切分的输出拼接」恒等于「整文过滤结果」。
    """

    MAX_UNIT_CHARS = 2048
    _UNIT_END_RE = re.compile(r"[。；;！？!?\n]|]]]")
    # 成对标签块：起始标签出现后、结束标签到达前一律持有
    _BLOCK_PAIRS = (
        ("[[[", "]]]"),
        ("<thought>", "</thought>"),
        ("<thinking>", "</thinking>"),
        ("[thought]", "[/thought]"),
        ("⟦", "⟧"),
    )
    # 无结束标记、语义上延续到文本末尾的拦截模式
    _TAIL_OPENERS = (re.compile(r"\[[a-zA-Z0-9_]+\] Result:"),)

    def __init__(self, sanitizer: Optional[Callable[[str], str]] = None):
        self._sanitizer = sanitizer or sanitize_answer_text
        self._pending = ""

    @property
    def pending(self) -> str:
        """尚未放行的尾部原文（流中断时可用于诊断，严禁直接下发）。"""
        return self._pending

    def feed(self, chunk: str) -> str:
        """喂入一个流式片段，返回此刻可安全下发的文本。"""
        self._pending += chunk or ""
        cut = self._safe_cut(self._pending)
        if cut <= 0:
            return ""
        unit, self._pending = self._pending[:cut], self._pending[cut:]
        return self._release(unit)

    def flush(self) -> str:
        """流结束时清空残余（残余作为完整单元过滤）。"""
        unit, self._pending = self._pending, ""
        return self._release(unit)

    def _release(self, unit: str) -> str:
        return self._sanitizer(unit) if unit else ""

    def _safe_cut(self, text: str) -> int:
        cut = 0
        for match in self._UNIT_END_RE.finditer(text):
            cut = match.end()
        if cut == 0 and len(text) > self.MAX_UNIT_CHARS:
            # 超长且无句末：退化为词边界切点（所有正则均不跨越空白）
            forced = text.rfind(" ", 0, self.MAX_UNIT_CHARS)
            cut = forced + 1 if forced > 0 else 0
        for opener, closer in self._BLOCK_PAIRS:
            opened = text.rfind(opener, 0, cut) if cut else -1
            if opened == -1:
                continue
            closed_at = text.find(closer, opened)
            if closed_at == -1 or closed_at >= cut:
                cut = opened
        for tail_opener in self._TAIL_OPENERS:
            match = tail_opener.search(text, 0, cut) if cut else None
            if match:
                cut = min(cut, match.start())
        return cut
