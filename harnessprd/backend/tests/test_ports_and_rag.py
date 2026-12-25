import asyncio

from services.ports import FakeHumanGatePort, FakeJobEventPort
from services.rag.chunking import chunk_text
from services.rag.citations import detect_unsupported_claims
from services.rag.retriever import rrf_fuse


def test_fake_job_event_port():
    async def _run():
        port = FakeJobEventPort()
        q = port.subscribe("j1")
        await port.publish("j1", {"type": "phase", "phase": "writing"})
        event = await asyncio.wait_for(q.get(), timeout=1)
        assert event["phase"] == "writing"

    asyncio.run(_run())


def test_fake_human_gate():
    async def _run():
        gate = FakeHumanGatePort([{"action": "revise", "feedback": "补用户故事"}])
        decision = await gate.request_decision("j1", {"type": "hitl"}, timeout=1)
        assert decision["action"] == "revise"

    asyncio.run(_run())


def test_chunk_and_rrf():
    chunks = chunk_text("段落一。\n\n" + ("内容" * 200), chunk_size=120, overlap=20)
    assert len(chunks) >= 2
    fused = rrf_fuse(
        [
            [{"id": "a", "score": 1.0, "retriever": "bm25"}],
            [{"id": "b", "score": 0.9, "retriever": "vector"}, {"id": "a", "score": 0.5, "retriever": "vector"}],
        ],
        top_k=2,
    )
    assert fused[0]["id"] == "a"


def test_unsupported_claims_without_citations():
    text = "必须保证永不宕机且绝对支持全部用户"
    claims = detect_unsupported_claims(text, [])
    assert claims
