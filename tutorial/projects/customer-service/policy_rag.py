"""客服与售后混合政策检索器（BM25 + 中文 N-gram + 条款号精确匹配 + 引用核验）。

不依赖外部向量库，纯本地确定性运行，确保每条政策回答均带 ``[CITE:P-xxx]`` 可核验引用。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_POLICIES_PATH = HERE / "data" / "policies.yaml"

_POLICY_ID_RE = re.compile(r"\b(P-[A-Z0-9\-]+)\b", re.IGNORECASE)
_ALNUM_RE = re.compile(r"[a-z0-9\-]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class PolicyDoc:
    policy_id: str
    title: str
    category: str
    keywords: Tuple[str, ...]
    content: str


@dataclass(frozen=True)
class PolicyHit:
    doc: PolicyDoc
    score: float
    matched_terms: Tuple[str, ...]


def _tokenize(text: str) -> List[str]:
    """中英混合分词：英文/数字按词切分，中文按 unigram + bigram 切分，覆盖短语与单字。"""
    lowered = (text or "").lower()
    tokens: List[str] = _ALNUM_RE.findall(lowered)
    for run in _CJK_RE.findall(lowered):
        tokens.extend(list(run))
        if len(run) >= 2:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class PolicyRAGIndex:
    """Okapi BM25 + 关键词加权 + 条款 ID 精确命中的本地政策检索引擎。"""

    def __init__(self, docs: Sequence[PolicyDoc], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.docs: List[PolicyDoc] = list(docs)
        self.by_id: Dict[str, PolicyDoc] = {d.policy_id: d for d in self.docs}
        self.k1 = k1
        self.b = b

        self._doc_tokens: List[List[str]] = []
        self._doc_tf: List[Dict[str, int]] = []
        self._df: Dict[str, int] = {}

        for doc in self.docs:
            joined = f"{doc.policy_id} {doc.title} {doc.category} {' '.join(doc.keywords)} {doc.content}"
            toks = _tokenize(joined)
            self._doc_tokens.append(toks)
            tf: Dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            self._doc_tf.append(tf)
            for t in tf:
                self._df[t] = self._df.get(t, 0) + 1

        self._avgdl = (
            sum(len(t) for t in self._doc_tokens) / len(self._doc_tokens)
            if self._doc_tokens
            else 1.0
        )

    @classmethod
    def from_yaml(cls, path: Optional[Path | str] = None) -> "PolicyRAGIndex":
        eff_path = Path(path) if path else DEFAULT_POLICIES_PATH
        raw = yaml.safe_load(eff_path.read_text(encoding="utf-8")) or {}
        docs: List[PolicyDoc] = []
        for item in raw.get("policies", []):
            docs.append(
                PolicyDoc(
                    policy_id=str(item["policy_id"]).strip(),
                    title=str(item.get("title") or "").strip(),
                    category=str(item.get("category") or "").strip(),
                    keywords=tuple(str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()),
                    content=str(item["content"]).strip(),
                )
            )
        return cls(docs)

    def search(self, query: str, *, top_k: int = 3, min_score: float = 0.8) -> List[PolicyHit]:
        q = (query or "").strip()
        if not q or not self.docs:
            return []

        exact_ids = {m.group(1).upper() for m in _POLICY_ID_RE.finditer(q)}
        q_tokens = _tokenize(q)
        n_docs = len(self.docs)

        hits: List[PolicyHit] = []
        for idx, doc in enumerate(self.docs):
            tf = self._doc_tf[idx]
            dl = len(self._doc_tokens[idx]) or 1
            score = 0.0
            matched: List[str] = []

            # 1. 条款号精确命中高权重
            if doc.policy_id.upper() in exact_ids:
                score += 10.0
                matched.append(doc.policy_id)

            # 2. 关键词词典显式命中加权
            for kw in doc.keywords:
                if kw.lower() in q.lower():
                    score += 3.0
                    matched.append(kw)

            # 3. Okapi BM25 词项打分
            for tok in set(q_tokens):
                freq = tf.get(tok, 0)
                if freq <= 0:
                    continue
                df = self._df.get(tok, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1.0 - self.b + self.b * dl / self._avgdl)
                score += idf * (freq * (self.k1 + 1.0)) / denom
                if len(tok) >= 2 and tok not in matched:
                    matched.append(tok)

            if score >= min_score and matched:
                hits.append(PolicyHit(doc=doc, score=round(score, 3), matched_terms=tuple(matched[:6])))

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]

    def verify_citation(self, policy_id: str, quote: str) -> bool:
        doc = self.by_id.get((policy_id or "").strip())
        cleaned = (quote or "").strip()
        return bool(doc and cleaned and cleaned in doc.content)

    def format_grounded_reply(self, hits: Sequence[PolicyHit]) -> Tuple[str, str]:
        """根据检索结果拼装带 ``[CITE:P-xxx]`` 的核验回答，返回 `(reply, primary_policy_id)`。"""
        if not hits:
            return "未检索到匹配的售后政策条款，请转人工客服确认。", ""
        primary = hits[0].doc
        assert self.verify_citation(primary.policy_id, primary.content)
        lines = [f"根据售后政策（{primary.policy_id} · {primary.title}）：{primary.content} [CITE:{primary.policy_id}]"]
        if len(hits) > 1 and hits[1].score >= hits[0].score * 0.65:
            sec = hits[1].doc
            lines.append(f"相关参考（{sec.policy_id} · {sec.title}）：{sec.content} [CITE:{sec.policy_id}]")
        return "\n".join(lines), primary.policy_id

    def format_customer_reply(self, hits: Sequence[PolicyHit]) -> Tuple[str, str]:
        """面向普通客户的安全回答：保留自然中文政策依据，剥离 ``[CITE:...]`` 与内部编号。"""
        if not hits:
            return "未检索到匹配的售后政策条款，请转人工客服确认。", ""
        primary = hits[0].doc
        assert self.verify_citation(primary.policy_id, primary.content)
        lines = [f"根据售后《{primary.title}》：{primary.content}"]
        if len(hits) > 1 and hits[1].score >= hits[0].score * 0.65:
            sec = hits[1].doc
            lines.append(f"补充参考《{sec.title}》：{sec.content}")
        return "\n".join(lines), primary.policy_id
