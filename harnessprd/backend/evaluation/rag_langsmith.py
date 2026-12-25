"""
LangSmith RAG 量化评测：Dataset + evaluate(Target) + Hit@K / MRR Evaluator。

这是口述「LangSmith 五件事」里最可演示的一条工程路径：
1. sync_rag_dataset：本地 golden.json → Smith Dataset（按 case_id 去重）
2. make_rag_target：真实调用 search_with_citations（不是假 Target）
3. make_rag_evaluators：Hit@K / MRR 自定义评分
4. run_rag_langsmith_experiment：evaluate(..., experiment_prefix=...)
   改策略后换 prefix 复跑同一 Dataset = 轻量「Prompt/策略版本对比」

用法（在 backend/ 目录）:
  python -m evaluation rag --dataset ../evals/rag/golden.json --k 5
  python -m evaluation rag --experiment-prefix rag-bm25-only

指标纯函数 hit_at_k / mrr_score 可无 Key 单测；evaluate 需 LANGSMITH_API_KEY。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from evaluation.langsmith_runner import ensure_langsmith_env
from evaluation.paths import EVALS_ROOT, REPO_ROOT

DEFAULT_DATASET_NAME = "harnessprd-rag-golden"
DEFAULT_GOLDEN = EVALS_ROOT / "rag" / "golden.json"


def hit_at_k(results: List[Dict[str, Any]], terms: List[str], k: int) -> bool:
    """Top-K 正文/标题是否命中任一 relevant_terms。"""
    blob = " ".join(
        (r.get("content") or "") + " " + str((r.get("citation") or {}).get("title") or "")
        for r in results[:k]
    ).lower()
    return any(t.lower() in blob for t in terms)


def mrr_score(results: List[Dict[str, Any]], terms: List[str]) -> float:
    """首个相关结果的倒数排名；无命中为 0。"""
    for i, r in enumerate(results, 1):
        blob = (
            (r.get("content") or "")
            + " "
            + str((r.get("citation") or {}).get("title") or "")
        ).lower()
        if any(t.lower() in blob for t in terms):
            return 1.0 / i
    return 0.0


def _load_cases(dataset_path: Path) -> List[Dict[str, Any]]:
    path = dataset_path if dataset_path.is_absolute() else (REPO_ROOT / dataset_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"找不到 RAG 评测集: {path}")
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"评测集为空或格式错误: {path}")
    return cases


def sync_rag_dataset(
    cases: List[Dict[str, Any]],
    *,
    dataset_name: str = DEFAULT_DATASET_NAME,
    k: int = 5,
) -> Any:
    """
    把本地 golden JSON 同步到 LangSmith Dataset。
    按 case id 去重：同 id 先删再建，保证可重复跑。
    """
    from langsmith import Client

    ensure_langsmith_env()
    client = Client()
    datasets = list(client.list_datasets(dataset_name=dataset_name))
    if datasets:
        dataset = datasets[0]
    else:
        dataset = client.create_dataset(
            dataset_name=dataset_name,
            description="HarnessPRD RAG Hit@K / MRR golden set",
        )

    existing = {
        (ex.inputs or {}).get("case_id"): ex
        for ex in client.list_examples(dataset_id=dataset.id)
        if (ex.inputs or {}).get("case_id")
    }
    for case in cases:
        case_id = str(case.get("id") or "")
        if not case_id:
            continue
        old = existing.get(case_id)
        if old is not None:
            client.delete_example(old.id)
        client.create_example(
            inputs={
                "case_id": case_id,
                "query": case.get("query") or "",
                "k": int(k),
                "collections": case.get("relevant_collections"),
            },
            outputs={
                "relevant_terms": case.get("relevant_terms") or [],
            },
            metadata={"source": "evals/rag"},
            dataset_id=dataset.id,
        )
    return dataset


def _prepare_index() -> None:
    """评测前确保 skills 索引可用（与旧 rag_eval 一致）。"""
    from db.database import init_db
    from services.rag.indexer import index_skills

    init_db()
    index_skills()


def make_rag_target(*, default_k: int = 5):
    """构造 evaluate 用的 target：真实调用 search_with_citations。"""

    def rag_target(inputs: Dict[str, Any]) -> Dict[str, Any]:
        from services.rag.retriever import search_with_citations

        query = str(inputs.get("query") or "")
        k = int(inputs.get("k") or default_k)
        collections = inputs.get("collections")
        pack = search_with_citations(
            query,
            user_id="system",
            collections=collections if isinstance(collections, list) else None,
            top_k=k,
        )
        results = pack.get("results") or []
        return {
            "case_id": inputs.get("case_id"),
            "results": results,
            "citations": pack.get("citations") or [],
            "degradation": pack.get("degradation") or {},
            "top_titles": [
                (r.get("citation") or {}).get("title") for r in results[:3]
            ],
        }

    return rag_target


def make_rag_evaluators(*, default_k: int = 5):
    """Hit@K / MRR 两个 evaluator（返回 list[dict] 以兼容现有 langsmith 用法）。"""

    def hit_at_k_evaluator(run, example):  # noqa: ANN001
        outputs = (run.outputs or {}) if run is not None else {}
        ref = (example.outputs or {}) if example is not None else {}
        inputs = (example.inputs or {}) if example is not None else {}
        results = outputs.get("results") or []
        terms = list(ref.get("relevant_terms") or [])
        k = int(inputs.get("k") or default_k)
        hit = hit_at_k(results, terms, k) if terms else False
        return [
            {
                "key": f"hit_at_{k}",
                "score": 1.0 if hit else 0.0,
                "comment": f"case={inputs.get('case_id')} hit={hit}",
            }
        ]

    def mrr_evaluator(run, example):  # noqa: ANN001
        outputs = (run.outputs or {}) if run is not None else {}
        ref = (example.outputs or {}) if example is not None else {}
        inputs = (example.inputs or {}) if example is not None else {}
        results = outputs.get("results") or []
        terms = list(ref.get("relevant_terms") or [])
        rr = mrr_score(results, terms) if terms else 0.0
        return [
            {
                "key": "mrr",
                "score": float(rr),
                "comment": f"case={inputs.get('case_id')} mrr={rr:.4f}",
            }
        ]

    return [hit_at_k_evaluator, mrr_evaluator]


def run_rag_langsmith_experiment(
    *,
    dataset_path: Path = DEFAULT_GOLDEN,
    dataset_name: str = DEFAULT_DATASET_NAME,
    k: int = 5,
    experiment_prefix: Optional[str] = None,
    max_concurrency: int = 2,
) -> Dict[str, Any]:
    """
    完整流程：同步 Dataset → evaluate(检索 Target + 指标) → 返回摘要。
    """
    from langsmith import evaluate

    ensure_langsmith_env()
    cases = _load_cases(Path(dataset_path))
    _prepare_index()
    dataset = sync_rag_dataset(cases, dataset_name=dataset_name, k=k)

    prefix = experiment_prefix or f"rag-hit-mrr-k{k}"
    results = evaluate(
        make_rag_target(default_k=k),
        data=dataset_name,
        evaluators=make_rag_evaluators(default_k=k),
        experiment_prefix=prefix,
        metadata={
            "k": k,
            "dataset_path": str(dataset_path),
            "mode": "rag_hit_mrr",
            "n_cases": len(cases),
        },
        max_concurrency=max_concurrency,
        upload_results=True,
    )

    summary = _summarize_experiment(results, k=k, n_cases=len(cases))
    summary.update(
        {
            "dataset": dataset_name,
            "dataset_id": str(getattr(dataset, "id", "")),
            "experiment_prefix": prefix,
            "experiment": str(getattr(results, "experiment_name", None) or results),
            "published_at": datetime.now(timezone.utc).isoformat(),
            "k": k,
            "n": len(cases),
        }
    )
    return summary


def _summarize_experiment(results: Any, *, k: int, n_cases: int) -> Dict[str, Any]:
    """尽力从 evaluate 返回值抽出平均分；失败则只返回占位。"""
    hit_key = f"hit_at_{k}"
    hit_scores: List[float] = []
    mrr_scores: List[float] = []
    try:
        # ExperimentResults 可迭代为行；不同版本字段略有差异
        for row in results:
            # row 可能是 dict 或带 results/evaluation_results 的对象
            ev = None
            if isinstance(row, dict):
                ev = row.get("evaluation_results") or row.get("feedback") or row
            else:
                ev = getattr(row, "evaluation_results", None) or getattr(row, "dict", lambda: {})()
            if ev is None:
                continue
            # evaluation_results 常见形态：{"results": [EvaluationResult, ...]}
            items = ev.get("results") if isinstance(ev, dict) else None
            if items is None and isinstance(ev, dict):
                # 扁平 key -> score
                if hit_key in ev:
                    hit_scores.append(float(ev[hit_key]))
                if "mrr" in ev:
                    mrr_scores.append(float(ev["mrr"]))
                continue
            for item in items or []:
                key = getattr(item, "key", None) or (item.get("key") if isinstance(item, dict) else None)
                score = getattr(item, "score", None)
                if score is None and isinstance(item, dict):
                    score = item.get("score")
                if key == hit_key and score is not None:
                    hit_scores.append(float(score))
                if key == "mrr" and score is not None:
                    mrr_scores.append(float(score))
    except Exception:
        pass

    out: Dict[str, Any] = {
        "note": "打开 LangSmith 控制台查看 Experiment 明细与回归对比",
    }
    if hit_scores:
        out[f"hit@{k}"] = sum(hit_scores) / max(len(hit_scores), 1)
        out["hit_count"] = len(hit_scores)
    else:
        out[f"hit@{k}"] = None
        out["hit_count"] = 0
    if mrr_scores:
        out["mrr"] = sum(mrr_scores) / max(len(mrr_scores), 1)
        out["mrr_count"] = len(mrr_scores)
    else:
        out["mrr"] = None
        out["mrr_count"] = 0
    out["n_cases"] = n_cases
    return out
