"""Replay latest empty PRD job payload through the graph once (debug)."""
import asyncio
import json
import sqlite3
from pathlib import Path


async def main() -> None:
    con = sqlite3.connect("data/sessions.db")
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT id, payload_json, status, draft_content FROM generation_jobs "
        "WHERE artifact='prd' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    print("job", row["id"], row["status"], "draft_len", len(row["draft_content"] or ""))
    payload = json.loads(row["payload_json"])
    print("payload keys", payload.keys())
    print("summary keys", (payload.get("requirements_summary") or {}).keys())

    from services.graphs.runner import run_artifact_graph

    n = 0
    async for event in run_artifact_graph("prd", payload, job_id=row["id"], user_id=None):
        n += 1
        et = event.get("type")
        content = event.get("content") or event.get("final_prd") or ""
        preview = (content[:80] + "...") if isinstance(content, str) and len(content) > 80 else content
        print(f"event#{n}", et, "keys", list(event.keys()), "preview", repr(preview)[:120])
        if n >= 20:
            print("... truncated")
            break
    print("total_events", n)


if __name__ == "__main__":
    asyncio.run(main())
