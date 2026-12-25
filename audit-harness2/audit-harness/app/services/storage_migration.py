"""Offline SQLite relocation; preserve history while changing authoritative file paths."""

import json
import sqlite3


def relocate_database(source, destination, replacements):
    if destination.exists():
        raise ValueError("目标数据库已存在，不能覆盖其他实例的数据")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as old, sqlite3.connect(destination) as new:
        old.backup(new)

    def replace(value):
        if isinstance(value, str):
            for before, after in replacements:
                if value == before or value.startswith(before.rstrip("/") + "/"):
                    return after + value[len(before) :]
        if isinstance(value, list):
            return [replace(item) for item in value]
        if isinstance(value, dict):
            return {key: replace(item) for key, item in value.items()}
        return value

    with sqlite3.connect(destination) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        count = 0
        for table in tables:
            if table.startswith("sqlite_"):
                continue
            quoted = '"' + table.replace('"', '""') + '"'
            columns = list(db.execute("PRAGMA table_info(" + quoted + ")"))
            for column in columns:
                name, kind = column[1], column[2].upper()
                # Relocate stored JSON references and explicit filesystem paths,
                # never arbitrary human text, commands or signed evidence blobs.
                if kind != "JSON" and name not in {"path", "workspace_path"}:
                    continue
                field = '"' + name.replace('"', '""') + '"'
                for rowid, value in db.execute(f"SELECT rowid,{field} FROM {quoted}").fetchall():
                    if value is None:
                        continue
                    parsed = json.loads(value) if kind == "JSON" else value
                    changed = replace(parsed)
                    if changed != parsed:
                        db.execute(
                            f"UPDATE {quoted} SET {field}=? WHERE rowid=?",
                            (
                                json.dumps(changed, ensure_ascii=False)
                                if kind == "JSON"
                                else changed,
                                rowid,
                            ),
                        )
                        count += 1
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    return {"updated_path_fields": count, "integrity": "ok"}
