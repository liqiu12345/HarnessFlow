"""Hit@K / MRR 纯函数单测（不依赖 LangSmith API Key）。"""

from evaluation.rag_langsmith import hit_at_k, mrr_score


def _hit(content: str, title: str = "") -> dict:
    return {"content": content, "citation": {"title": title}}


def test_hit_at_k_true_within_k():
    results = [
        _hit("无关内容"),
        _hit("这里提到了 interrupt 人审挂起"),
        _hit("其他"),
    ]
    assert hit_at_k(results, ["interrupt"], k=2) is True
    assert hit_at_k(results, ["interrupt"], k=1) is False


def test_hit_at_k_title_counts():
    results = [_hit("正文无词", title="MemorySaver checkpoint")]
    assert hit_at_k(results, ["MemorySaver"], k=1) is True


def test_hit_at_k_empty_terms_or_results():
    assert hit_at_k([], ["x"], k=5) is False
    assert hit_at_k([_hit("x")], [], k=5) is False


def test_mrr_first_rank():
    results = [_hit("命中 milvus"), _hit("其他")]
    assert mrr_score(results, ["milvus"]) == 1.0


def test_mrr_second_rank():
    results = [_hit("无关"), _hit("命中 milvus")]
    assert mrr_score(results, ["milvus"]) == 0.5


def test_mrr_miss():
    results = [_hit("完全无关"), _hit("还是无关")]
    assert mrr_score(results, ["milvus"]) == 0.0


def test_mrr_case_insensitive():
    results = [_hit("HITL Gate")]
    assert mrr_score(results, ["hitl"]) == 1.0
