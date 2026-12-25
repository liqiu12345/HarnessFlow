from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class RunStore:
    """Tiny JSON index so the web UI can find project path by run_id."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "runs_index.json"
        self._lock = threading.Lock()
        if not self.path.exists():
            self._write({"runs": []})

    def _read(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def add(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read()
            record = {**record, "created_at": record.get("created_at") or _utc_now()}
            data["runs"].insert(0, record)
            data["runs"] = data["runs"][:100]
            self._write(data)
            return record

    def update(self, run_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            data = self._read()
            for item in data["runs"]:
                if item.get("run_id") == run_id or item.get("web_id") == run_id:
                    item.update(fields)
                    item["updated_at"] = _utc_now()
                    self._write(data)
                    return item
            return None

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            data = self._read()
            for item in data["runs"]:
                if item.get("run_id") == run_id or item.get("web_id") == run_id:
                    return item
            return None

    def list(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read()
            return list(data.get("runs") or [])[:limit]
