import json
import sqlite3
from pathlib import Path

con = sqlite3.connect("data/sessions.db")
con.row_factory = sqlite3.Row
row = con.execute(
    """
    SELECT id, session_id, status, phase, error, draft_content, result_json,
           created_at, updated_at
    FROM generation_jobs
    WHERE artifact='prd'
    ORDER BY created_at DESC
    LIMIT 1
    """
).fetchone()
d = dict(row)
for k in ("draft_content", "result_json", "error"):
    v = d.get(k)
    if isinstance(v, str) and len(v) > 500:
        d[k] = v[:500] + "..."
print(json.dumps(d, ensure_ascii=False, indent=2))
