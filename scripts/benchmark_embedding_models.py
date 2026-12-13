# -*- coding: utf-8 -*-
"""
Embedding 模型离线效果对比评测脚本
=================================
基于 official_chunks_preview.json 与口语化/同义改写医保审计测试题，
在内存中隔离建库并对比各候选 Embedding 模型的 Hit@1 / Hit@3 / Hit@5 / MRR 与耗时。
全程不修改磁盘已有 FAISS / Milvus 索引。

用法示例:
  python scripts/benchmark_embedding_models.py
  python scripts/benchmark_embedding_models.py --models paraphrase-multilingual-MiniLM-L12-v2 BAAI/bge-small-zh-v1.5
  python scripts/benchmark_embedding_models.py --include-remote
"""

import argparse
import asyncio
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
else:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

sys.path.insert(0, os.path.abspath("."))

from app.core.memory.embedding import LocalEmbeddingEngine  # noqa: E402

DEFAULT_CORPUS_PATH = "data/knowledge_base/regulations/official_chunks_preview.json"

# 刻意采用口语化、同义改写提问（尽量少与法条原文字面重合），以检验真实语义召回能力
EVAL_CASES: List[Dict[str, str]] = [
    {
        "query": "把病人拆分多次办理出入院，或者人没住在医院里却算住院床位费，按什么条款罚？",
        "expected_title": "第二十五条",
    },
    {
        "query": "做胆囊微创切除的时候顺便处理了粘连，能不能另外多收一个粘连松解的费用？",
        "expected_title": "腹腔镜胆囊切除术",
    },
    {
        "query": "ICU 已经收了特级护理费，还能不能单独再收吸痰和物理降温的钱？",
        "expected_title": "重症监护病房特级护理",
    },
    {
        "query": "男病人账单里出现了妇科栓剂怎么处理？",
        "expected_title": "保妇康栓",
    },
    {
        "query": "血红蛋白高于90能不能报销促红素，一次最多开几天？",
        "expected_title": "重组人促红素",
    },
    {
        "query": "拿别人的医保卡去医院看病买药，或者把药倒卖赚钱违规吗？",
        "expected_title": "第十四条",
    },
    {
        "query": "改病历、造假发票骗医保钱，最重会怎么处罚？",
        "expected_title": "第二十六条",
    },
    {
        "query": "突击检查医院的时候，检查组至少要几个人，有熟人要避嫌吗？",
        "expected_title": "第十三条",
    },
    {
        "query": "被吊销协议的医院老板，多久不能再干定点医药机构？",
        "expected_title": "第二十七条",
    },
    {
        "query": "医生给病人用医保目录外的自费项目，必须先做什么？",
        "expected_title": "第十五条",
    },
    {
        "query": "审计人员去医院查账，医院能以商业机密为由不让看进销存和监控吗？",
        "expected_title": "第十六条",
    },
    {
        "query": "什么情况下医保局会不打招呼直接上门突击检查？",
        "expected_title": "第十条",
    },
]


def _l2_normalize(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


def _reset_singleton_engine(
    model_name: str,
    remote_base_url: str = "",
) -> LocalEmbeddingEngine:
    """隔离切换单次评测的模型配置，避免跨模型状态污染。"""
    os.environ["DISABLE_LOCAL_EMBEDDING"] = "false"
    os.environ["HF_HUB_OFFLINE"] = "0"
    if remote_base_url:
        os.environ["RAG_EMBED_BASE_URL"] = remote_base_url
    else:
        os.environ.pop("RAG_EMBED_BASE_URL", None)
    os.environ["RAG_EMBED_MODEL"] = model_name

    engine = LocalEmbeddingEngine()
    engine._explicit_model_name = None
    engine.model = None
    engine._loaded_model_name = None
    engine._load_attempted_for = None
    return engine


def evaluate_model(
    model_label: str,
    model_name: str,
    chunks: List[Dict[str, Any]],
    remote_base_url: str = "",
) -> Dict[str, Any]:
    engine = _reset_singleton_engine(model_name, remote_base_url=remote_base_url)
    doc_texts = [f"{c.get('title', '')}\n{c.get('text', '')}" for c in chunks]

    t0 = time.perf_counter()
    doc_vecs = np.array(engine.embed_documents(doc_texts), dtype=np.float32)
    doc_elapsed_ms = (time.perf_counter() - t0) * 1000

    # 全零向量说明模型加载或远程调用失败，直接标记失败
    if doc_vecs.size == 0 or float(np.linalg.norm(doc_vecs)) == 0.0:
        return {
            "label": model_label,
            "model_name": model_name,
            "status": "FAILED",
            "error": "生成了全零向量（本地模型未就绪或远程 API 不可用）",
        }

    doc_mat = _l2_normalize(doc_vecs)
    dim = int(doc_mat.shape[1])

    hit_1 = 0
    hit_3 = 0
    hit_5 = 0
    mrr_sum = 0.0
    query_times_ms: List[float] = []
    misses: List[Dict[str, Any]] = []

    for case in EVAL_CASES:
        q = case["query"]
        expected = case["expected_title"]

        qt0 = time.perf_counter()
        qv = np.array(engine.embed_query(q), dtype=np.float32)
        query_times_ms.append((time.perf_counter() - qt0) * 1000)

        qnorm = float(np.linalg.norm(qv))
        if qnorm == 0.0:
            misses.append({"query": q, "expected": expected, "top1": "<ZERO_VEC>"})
            continue

        scores = doc_mat @ (qv / qnorm)
        ranked_indices = np.argsort(-scores)

        rank: Optional[int] = None
        for pos, idx in enumerate(ranked_indices, start=1):
            if expected in chunks[int(idx)].get("title", ""):
                rank = pos
                break

        if rank == 1:
            hit_1 += 1
        else:
            top1_title = chunks[int(ranked_indices[0])].get("title", "")
            misses.append(
                {
                    "query": q,
                    "expected": expected,
                    "actual_rank": rank,
                    "top1": top1_title,
                }
            )

        if rank is not None and rank <= 3:
            hit_3 += 1
        if rank is not None and rank <= 5:
            hit_5 += 1
        if rank is not None:
            mrr_sum += 1.0 / rank

    total = len(EVAL_CASES)
    return {
        "label": model_label,
        "model_name": model_name,
        "status": "OK",
        "dim": dim,
        "total_cases": total,
        "hit@1": round(hit_1 / total, 4),
        "hit@3": round(hit_3 / total, 4),
        "hit@5": round(hit_5 / total, 4),
        "mrr": round(mrr_sum / total, 4),
        "doc_encode_ms": round(doc_elapsed_ms, 1),
        "avg_query_ms": round(sum(query_times_ms) / len(query_times_ms), 1),
        "misses": misses,
    }


def _rrf_rank(ranked_lists: List[List[int]], k: int = 60) -> List[int]:
    """与 app.core.rag.rag_fusion_ranker 同构的 RRF 倒数秩融合。"""
    scores: Dict[int, float] = {}
    for lst in ranked_lists:
        for rank, idx in enumerate(lst, start=1):
            scores[idx] = scores.get(idx, 0.0) + 1.0 / (k + rank)
    return [idx for idx, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True)]


async def run_mqe_hyde_ablation(
    model_name: str,
    chunks: List[Dict[str, Any]],
    sample_count: int = 4,
) -> Dict[str, Any]:
    """小样本 MQE / HyDE 四组消融对比（每题仅生成 1 次 MQE + 1 次 HyDE，跨组复用节省 Token）。"""
    from app.core.memory.rag_utils import generate_hyde_document, generate_mqe_queries

    # 优先挑出包含那 2 道硬骨头题（第十四条、第十条）+ 前 2 道常规题，共 sample_count 题
    hard_titles = {"第十四条", "第十条"}
    hard_cases = [c for c in EVAL_CASES if c["expected_title"] in hard_titles]
    normal_cases = [c for c in EVAL_CASES if c["expected_title"] not in hard_titles]
    selected_cases = (hard_cases + normal_cases)[:sample_count]

    print("=" * 80)
    print(f"🧪 MQE / HyDE 小量消融对比 | 底座模型: {model_name} | 抽样: {len(selected_cases)} 题")
    print("=" * 80)

    engine = _reset_singleton_engine(model_name)
    doc_texts = [f"{c.get('title', '')}\n{c.get('text', '')}" for c in chunks]
    doc_vecs = np.array(engine.embed_documents(doc_texts), dtype=np.float32)
    doc_mat = _l2_normalize(doc_vecs)

    def _dense_rank(q_text: str) -> List[int]:
        qv = np.array(engine.embed_query(q_text), dtype=np.float32)
        qnorm = float(np.linalg.norm(qv))
        if qnorm == 0.0:
            return list(range(len(chunks)))
        scores = doc_mat @ (qv / qnorm)
        return [int(i) for i in np.argsort(-scores)]

    # 1. 为抽样题一次性生成 MQE(n=2) 和 HyDE，节省 LLM Token
    prepared: List[Dict[str, Any]] = []
    for case in selected_cases:
        q = case["query"]
        t0 = time.perf_counter()
        mqe_list = await generate_mqe_queries(q, n=2)
        mqe_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        hyde_doc = await generate_hyde_document(q)
        hyde_ms = (time.perf_counter() - t1) * 1000

        base_rank = _dense_rank(q)
        mqe_ranks = [_dense_rank(mq) for mq in mqe_list]
        hyde_ranks = [_dense_rank(hyde_doc)] if hyde_doc else []

        prepared.append(
            {
                "query": q,
                "expected_title": case["expected_title"],
                "mqe_queries": mqe_list,
                "hyde_preview": (hyde_doc or "")[:120],
                "mqe_ms": round(mqe_ms, 1),
                "hyde_ms": round(hyde_ms, 1),
                "base_rank": base_rank,
                "mqe_ranks": mqe_ranks,
                "hyde_ranks": hyde_ranks,
            }
        )

    modes = [
        ("1. 基线 (不带扩展)", False, False),
        ("2. 只带 MQE (n=2)", True, False),
        ("3. 只带 HyDE", False, True),
        ("4. MQE + HyDE 全开", True, True),
    ]

    summary: List[Dict[str, Any]] = []
    for label, use_mqe, use_hyde in modes:
        hit_1 = hit_3 = hit_5 = 0
        mrr_sum = 0.0
        extra_ms_list: List[float] = []
        per_case_ranks: List[Dict[str, Any]] = []

        for item in prepared:
            lists = [item["base_rank"]]
            extra_ms = 0.0
            if use_mqe:
                lists.extend(item["mqe_ranks"])
                extra_ms += item["mqe_ms"]
            if use_hyde:
                lists.extend(item["hyde_ranks"])
                extra_ms += item["hyde_ms"]
            extra_ms_list.append(extra_ms)

            fused = lists[0] if len(lists) == 1 else _rrf_rank(lists)
            rank: Optional[int] = None
            for pos, idx in enumerate(fused, start=1):
                if item["expected_title"] in chunks[idx].get("title", ""):
                    rank = pos
                    break
            if rank == 1:
                hit_1 += 1
            if rank is not None and rank <= 3:
                hit_3 += 1
            if rank is not None and rank <= 5:
                hit_5 += 1
            if rank is not None:
                mrr_sum += 1.0 / rank
            per_case_ranks.append(
                {"expected": item["expected_title"], "rank": rank}
            )

        n = len(prepared)
        summary.append(
            {
                "mode": label,
                "hit@1": round(hit_1 / n, 4),
                "hit@3": round(hit_3 / n, 4),
                "hit@5": round(hit_5 / n, 4),
                "mrr": round(mrr_sum / n, 4),
                "avg_llm_ms": round(sum(extra_ms_list) / n, 1),
                "per_case_ranks": per_case_ranks,
            }
        )

    print("\n📊 消融对比汇总")
    header = f"{'模式':<24} {'Hit@1':>7} {'Hit@3':>7} {'Hit@5':>7} {'MRR':>7} {'LLM扩展耗时(ms)':>16}"
    print(header)
    print("-" * len(header))
    for s in summary:
        print(
            f"{s['mode']:<24} {s['hit@1']*100:>6.1f}% {s['hit@3']*100:>6.1f}% "
            f"{s['hit@5']*100:>6.1f}% {s['mrr']:>7.4f} {s['avg_llm_ms']:>16.1f}"
        )

    print("\n🔍 逐题排名变化:")
    for i, item in enumerate(prepared):
        ranks_str = " | ".join(
            f"{s['mode'].split()[0]} Rank={s['per_case_ranks'][i]['rank']}" for s in summary
        )
        print(f"  - [{item['expected_title']}] {item['query']}")
        print(f"    {ranks_str}")

    return {"model": model_name, "samples": len(prepared), "summary": summary, "details": prepared}


def main():
    parser = argparse.ArgumentParser(description="对比不同 Embedding 模型的检索效果与耗时")
    parser.add_argument(
        "--corpus",
        default=DEFAULT_CORPUS_PATH,
        help=f"语料切片 JSON 路径 (默认: {DEFAULT_CORPUS_PATH})",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=["paraphrase-multilingual-MiniLM-L12-v2", "BAAI/bge-small-zh-v1.5"],
        help="要对比的本地 SentenceTransformer 模型列表",
    )
    parser.add_argument(
        "--include-remote",
        action="store_true",
        help="同时评测当前环境变量中的远程 API 模型 (RAG_EMBED_BASE_URL + RAG_EMBED_MODEL)",
    )
    parser.add_argument(
        "--output",
        default="",
        help="可选：将完整评测结果保存为 JSON 文件（例如 scratch/embedding_benchmark.json）",
    )
    parser.add_argument(
        "--ablation-mqe-hyde",
        action="store_true",
        help="运行小量 MQE / HyDE 四组消融对比（baseline / +MQE / +HyDE / +MQE+HyDE，会消耗少量轻量 LLM Token）",
    )
    parser.add_argument(
        "--ablation-samples",
        type=int,
        default=4,
        help="MQE/HyDE 消融实验抽样题数（默认 4 题，节省 Token）",
    )
    args = parser.parse_args()

    corpus_path = Path(args.corpus)
    if not corpus_path.exists():
        print(f"❌ 找不到语料文件: {corpus_path}")
        sys.exit(1)

    with open(corpus_path, "r", encoding="utf-8") as f:
        chunks = json.load(f)

    # 先保存初始远程 env，防止第一轮本地评测把它清掉
    saved_remote_url = os.getenv("RAG_EMBED_BASE_URL", "").strip()
    saved_remote_model = os.getenv("RAG_EMBED_MODEL", "").strip()

    if args.ablation_mqe_hyde:
        ablation_res = asyncio.run(
            run_mqe_hyde_ablation(
                model_name=args.models[0],
                chunks=chunks,
                sample_count=max(1, args.ablation_samples),
            )
        )
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(ablation_res, f, ensure_ascii=False, indent=2)
            print(f"\n💾 消融评测结果已导出至: {out_path}")
        return

    print("=" * 80)
    print(f"🧪 Embedding 离线效果对比评测 | 语料切片: {len(chunks)} 条 | 测试题: {len(EVAL_CASES)} 题")
    if args.ablation_mqe_hyde:
        ablation_res = asyncio.run(
            run_mqe_hyde_ablation(
                model_name=args.models[0],
                chunks=chunks,
                sample_count=max(1, args.ablation_samples),
            )
        )
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(ablation_res, f, ensure_ascii=False, indent=2)
            print(f"\n💾 消融评测结果已导出至: {out_path}")
        return

    print("=" * 80)

    results: List[Dict[str, Any]] = []
    for m in args.models:
        print(f"\n⏳ 正在评测本地模型: {m} ...")
        res = evaluate_model(model_label=f"local:{m}", model_name=m, chunks=chunks)
        results.append(res)

    if args.include_remote:
        if not saved_remote_url:
            print("\n⚠️ 未检测到 RAG_EMBED_BASE_URL，跳过远程 API 评测。")
        else:
            remote_model = saved_remote_model or "default-remote-embed"
            print(f"\n⏳ 正在评测远程 API 模型: {remote_model} ({saved_remote_url}) ...")
            res = evaluate_model(
                model_label=f"remote:{remote_model}",
                model_name=remote_model,
                chunks=chunks,
                remote_base_url=saved_remote_url,
            )
            results.append(res)

    print("\n" + "=" * 80)
    print("📊 对比汇总")
    if args.ablation_mqe_hyde:
        ablation_res = asyncio.run(
            run_mqe_hyde_ablation(
                model_name=args.models[0],
                chunks=chunks,
                sample_count=max(1, args.ablation_samples),
            )
        )
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(ablation_res, f, ensure_ascii=False, indent=2)
            print(f"\n💾 消融评测结果已导出至: {out_path}")
        return

    print("=" * 80)
    header = f"{'模型':<44} {'维度':>4} {'Hit@1':>7} {'Hit@3':>7} {'Hit@5':>7} {'MRR':>7} {'建库(ms)':>9} {'单查(ms)':>9}"
    print(header)
    print("-" * len(header))
    for r in results:
        if r["status"] != "OK":
            print(f"{r['label']:<44} FAILED: {r.get('error')}")
            continue
        print(
            f"{r['label']:<44} {r['dim']:>4} "
            f"{r['hit@1']*100:>6.1f}% {r['hit@3']*100:>6.1f}% {r['hit@5']*100:>6.1f}% "
            f"{r['mrr']:>7.4f} {r['doc_encode_ms']:>9.1f} {r['avg_query_ms']:>9.1f}"
        )

    for r in results:
        if r["status"] == "OK" and r["misses"]:
            print(f"\n🔍 [{r['label']}] Top-1 未命中明细 ({len(r['misses'])} 题):")
            for miss in r["misses"]:
                print(
                    f"  - 问: {miss['query']}\n"
                    f"    期望: {miss['expected']} | 实际Rank: {miss.get('actual_rank')} | Top1: {miss['top1']}"
                )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"\n💾 详细评测结果已导出至: {out_path}")


if __name__ == "__main__":
    main()
