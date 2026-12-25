import asyncio

from services.graphs.prd_graph import reset_collaboration_graph, run_collaboration_until_interrupt


async def main() -> None:
    reset_collaboration_graph()
    summary = {
        "product_name": "demo-health",
        "product_goal": 'GET /api/v1/health returns {"status":"ok"}',
        "target_users": ["ops"],
        "platform": "网页应用（Web App）",
        "mvp_features": [
            {
                "name": "health",
                "description": "GET /api/v1/health always 200",
                "user_value": "alive",
            }
        ],
        "in_scope": ["health endpoint"],
        "out_of_scope": ["auth"],
        "technical_constraints": {
            "backend": "Python stdlib",
            "deployment": "PORT env",
        },
        "non_functional_requirements": {
            "security": ["no auth"],
            "performance": ["n/a"],
        },
        "interaction_notes": ["GET health -> 200"],
        "ui_pages": [],
        "v2_features": [],
    }
    partial, payload, tid = await run_collaboration_until_interrupt(
        requirements_summary=summary,
        conversation_context="user: confirmed MVP health only",
        user_id="debug",
        session_id="debug-session",
        job_id="debug-job-async-cp",
        max_turns=8,
    )
    print("thread", tid)
    print("draft_len", len((partial.get("draft") or "")))
    print("hitl", payload is not None)
    print("draft_preview", (partial.get("draft") or "")[:300])
    print("checkpointer", (partial.get("degradation") or {}).get("checkpointer"))


if __name__ == "__main__":
    asyncio.run(main())
