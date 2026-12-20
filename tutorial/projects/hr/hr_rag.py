"""人力资源（HR）版本化员工手册混合检索器（Okapi BM25 + 中文 N-gram + 版本严格过滤）。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_HR_HANDBOOK_PATH = HERE / "data" / "hr_handbook.yaml"

_DOC_ID_RE = re.compile(r"\b(HR-[A-Z0-9\-]+)\b", re.IGNORECASE)
_ALNUM_RE = re.compile(r"[a-z0-9\-]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class HRPolicyDoc:
    doc_id: str
    version: str
    title: str
    category: str
    keywords: Tuple[str, ...]
    content: str


@dataclass(frozen=True)
class HRPolicyHit:
    doc: HRPolicyDoc
    score: float
    matched_terms: Tuple[str, ...]


def _tokenize(text: str) -> List[str]:
    lowered = (text or "").lower()
    tokens: List[str] = _ALNUM_RE.findall(lowered)
    for run in _CJK_RE.findall(lowered):
        tokens.extend(list(run))
        if len(run) >= 2:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class HRHandbookRAG:
    """按制度版本严格隔离的 Okapi BM25 员工手册检索引擎。"""

    def __init__(self, docs: Sequence[HRPolicyDoc], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.docs: List[HRPolicyDoc] = list(docs)
        self.by_id: Dict[str, HRPolicyDoc] = {d.doc_id: d for d in self.docs}
        self.k1 = k1
        self.b = b
        self._doc_tokens: List[List[str]] = []
        self._doc_tf: List[Dict[str, int]] = []
        self._df: Dict[str, int] = {}

        for doc in self.docs:
            joined = f"{doc.doc_id} {doc.title} {doc.category} {' '.join(doc.keywords)} {doc.content}"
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
    def from_yaml(cls, path: Optional[Path | str] = None) -> "HRHandbookRAG":
        eff = Path(path) if path else DEFAULT_HR_HANDBOOK_PATH
        raw = yaml.safe_load(eff.read_text(encoding="utf-8")) or {}
        docs: List[HRPolicyDoc] = []
        for item in raw.get("policies", []):
            docs.append(
                HRPolicyDoc(
                    doc_id=str(item["doc_id"]).strip(),
                    version=str(item.get("version") or raw.get("version") or "2026-v1").strip(),
                    title=str(item.get("title") or "").strip(),
                    category=str(item.get("category") or "").strip(),
                    keywords=tuple(str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()),
                    content=str(item["content"]).strip(),
                )
            )
        return cls(docs)

    def search(self, query: str, *, policy_version: str, top_k: int = 3, min_score: float = 0.8) -> List[HRPolicyHit]:
        q = (query or "").strip()
        ver = (policy_version or "").strip()
        if not q or not ver or not self.docs:
            return []

        exact_ids = {m.group(1).upper() for m in _DOC_ID_RE.finditer(q)}
        q_tokens = _tokenize(q)
        n_docs = len(self.docs)

        hits: List[HRPolicyHit] = []
        for idx, doc in enumerate(self.docs):
            if doc.version != ver:
                continue
            tf = self._doc_tf[idx]
            dl = len(self._doc_tokens[idx]) or 1
            score = 0.0
            matched: List[str] = []

            if doc.doc_id.upper() in exact_ids:
                score += 10.0
                matched.append(doc.doc_id)

            for kw in doc.keywords:
                if kw.lower() in q.lower():
                    score += 3.0
                    matched.append(kw)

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
                hits.append(HRPolicyHit(doc=doc, score=round(score, 3), matched_terms=tuple(matched[:6])))

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]

    def verify_citation(self, doc_id: str, quote: str) -> bool:
        doc = self.by_id.get((doc_id or "").strip())
        cleaned = (quote or "").strip()
        return bool(doc and cleaned and cleaned in doc.content)

    def format_grounded_reply(self, hits: Sequence[HRPolicyHit]) -> Tuple[str, str]:
        if not hits:
            return "未在当前版本制度中命中相关条款，请转 HR 确认。", ""
        primary = hits[0].doc
        assert self.verify_citation(primary.doc_id, primary.content)
        return (
            f"依据员工手册（{primary.doc_id}@{primary.version} · {primary.title}）："
            f"{primary.content} [CITE:{primary.doc_id}@{primary.version}]",
            primary.doc_id,
        )
