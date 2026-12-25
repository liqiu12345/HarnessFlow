import sqlite3
from pathlib import Path

db = Path("data/sessions.db")
con = sqlite3.connect(db)
con.row_factory = sqlite3.Row
tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
print("tables", tables)
for t in tables:
    if "job" in t.lower() or t.lower() in {"sessions", "session", "generation_jobs"}:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})").fetchall()]
        print("\n==", t, cols)
        rows = con.execute(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT 5").fetchall()
        for r in rows:
            d = dict(r)
            for k, v in list(d.items()):
                if isinstance(v, str) and len(v) > 200:
                    d[k] = v[:200] + "..."
            print(d)
