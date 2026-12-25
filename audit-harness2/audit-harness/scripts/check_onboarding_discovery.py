"""Optional bounded live-model check using generated, non-private Python projects only."""

import argparse
import asyncio
import json
import subprocess
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider
from app.schemas.environment import EnvironmentInput
from app.services.repository_acceptance_service import RepositoryAcceptanceService


def fixture(root, *, header):
    files = {
        "README.md": "Synthetic service. Entry: backend/main.py. API router mounted at /api.\n"
        + "Documentation filler.\n" * 400,
        "backend/main.py": """from fastapi import FastAPI
from backend.src.transport.router import router
app = FastAPI()
app.include_router(router, prefix="/api")
@app.get("/health")
def health():
    return {"status": "ok"}
""",
        "backend/src/transport/router.py": """from fastapi import APIRouter, Depends
from backend.src.transport.http.v1.endpoints.records import router as records
from backend.src.transport.auth import require_auth
router = APIRouter(prefix="/v1", dependencies=[Depends(require_auth)])
router.include_router(records)
""",
        "backend/src/transport/auth.py": (
            """from fastapi import Depends
from fastapi.security import APIKeyHeader
key = APIKeyHeader(name="X-Test-Key")
def require_auth(value=Depends(key)):
    return value
"""
            if header == "X-Test-Key"
            else """from fastapi import Depends
from fastapi.security import HTTPBearer
bearer = HTTPBearer()
def require_auth(value=Depends(bearer)):
    return value.credentials
"""
        ),
        "backend/src/transport/http/v1/endpoints/records.py": """from fastapi import APIRouter
from pydantic import BaseModel
router = APIRouter(prefix="/records")
class Record(BaseModel):
    key: str
class NodeList(BaseModel):
    nodes: list[Record]
class Index(BaseModel):
    data: NodeList
@router.get("", response_model=Index)
def index():
    return {"data": {"nodes": []}}
@router.get("/{record_key}", response_model=Record)
def detail(record_key: str):
    return {"key": record_key}
""",
    }
    files.update({f"scripts/{i:02}.py": "# Unrelated migration helper.\n" for i in range(35)})
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for args in (
        ["init", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=Fixture", "-c", "user.email=fixture@local", "commit", "-m", "synthetic"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


async def run(output):
    results = []
    for label, header in [("api-key", "X-Test-Key"), ("bearer", "Authorization")]:
        with tempfile.TemporaryDirectory(prefix="discovery-live-") as temp:
            root = Path(temp).resolve()
            repo = root / "repo"
            repo.mkdir()
            fixture(repo, header=header)
            settings = Settings(
                workspace_root=root / "state/jobs", local_access_root=root / "access"
            )
            env = EnvironmentInput(
                mode="existing",
                base_url="http://127.0.0.1:9999",
                readiness={"path": "/health"},
                auth_refs={header: "synthetic-reference-only"},
            )
            provider = OpenAICompatibleLlmProvider(settings)
            record = {"case": label, "model": settings.llm_model, "synthetic_only": True}
            try:
                value = await RepositoryAcceptanceService(settings, provider).generate(
                    repo, environment=env
                )
                paths = {t["path"] for t in (value.get("suite") or {}).get("tests", [])}
                tests = (value.get("suite") or {}).get("tests", [])
                checks = {
                    "list_discovered": "/api/v1/records" in paths,
                    "detail_discovered": "/api/v1/records/{record_key}" in paths,
                    "dynamic_binding": any(
                        t.get("skip_if_missing") and t.get("depends_on") for t in tests
                    ),
                    "deep_route_read": any(
                        "endpoints/records.py" in n for n in value["metadata"].get("files", [])
                    ),
                    "auth_catalogued": any(
                        r.get("authentication", "none") != "none" for r in value.get("catalog", [])
                    ),
                }
                record.update(checks=checks, passed=all(checks.values()), result=value)
            except Exception as exc:
                record.update(passed=False, error=type(exc).__name__ + ": " + str(exc)[:300])
            results.append(record)
            output.write_text(json.dumps(results, ensure_ascii=False, indent=2))
            print(
                json.dumps({k: v for k, v in record.items() if k != "result"}, ensure_ascii=False),
                flush=True,
            )
    return all(r["passed"] for r in results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output must be a fresh path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    raise SystemExit(0 if asyncio.run(run(args.output)) else 1)
