"""Compare cold, same-project and held-out project recall on Topic 8 fixtures."""

# ruff: noqa: E402
import asyncio
import json
import sys
from dataclasses import fields
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import audit_step, audit_artifact  # noqa: F401 (register ORM relationships)
from app.core.config import Settings
from app.memory.recovery_memory import RecoveryMemoryStore, RecoverySignature
from eval.runner.audit_exec import IsolatedServer, _snapshot
from scripts.verify_recovery_topic8 import RUNTIME


async def seed_cross(db, decision):
    # Synthetic donor identities isolate recall from the cost of ten donor audits.
    sig = RecoverySignature(
        **{f.name: decision["signature"][f.name] for f in fields(RecoverySignature)}
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            store = RecoveryMemoryStore(session, Settings())
            for n in range(10):
                await store.record_success(
                    repo=f"project:controlled-donor-{n % 3}",
                    signature=sig,
                    action=decision["action"],
                    audit_id=f"controlled-{n}",
                    duration_ms=None,
                    runtime="python",
                    framework=None,
                    services=[],
                )
    finally:
        await engine.dispose()


def main(output):
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    cold_decision = None
    for group in ("cold_and_project", "cross"):
        group_dir = output / group
        fixtures = ROOT / "eval/fixtures/projects/recovery_extended"
        repos = {}
        for case in ("slow_start", "permanent_timeout"):
            repo = group_dir / "snapshots" / case
            _snapshot(fixtures / case, repo, drop_suite=False)
            repos[case] = repo
        with IsolatedServer(group_dir, "recovery_on", RUNTIME) as server:
            ids = {case: server.register(repo) for case, repo in repos.items()}
            if group == "cross":
                assert cold_decision is not None
                asyncio.run(seed_cross(server.base / "audit.db", cold_decision))
            groups = ["cold", "project"] if group == "cold_and_project" else ["cross"]
            for history in groups:
                for case, repo in repos.items():
                    start = monotonic()
                    audit, report = server.submit(
                        repo, (repo / "API.md").read_text(), 180, ids[case]
                    )
                    (output / f"{history}-{case}.json").write_text(
                        json.dumps(report, ensure_ascii=False, indent=2)
                    )
                    recovery = report.get("recovery") or {}
                    decision = recovery.get("decision") or {}
                    row = dict(
                        history=history,
                        case=case,
                        audit=audit,
                        project_id=ids[case],
                        source=decision.get("memory_source"),
                        budget=decision.get("retry_budget"),
                        attempts=recovery.get("attempts", []),
                        api=report.get("api_validation", {}).get("passed_tests"),
                        decision=decision,
                        seconds=round(monotonic() - start, 2),
                    )
                    rows.append(row)
                    (output / "observations.json").write_text(
                        json.dumps(rows, ensure_ascii=False, indent=2)
                    )
                    print(history, case, audit, row["source"], row["api"], flush=True)
                    if history == "cold" and case == "slow_start":
                        cold_decision = decision
                        if "signature" not in decision:
                            raise RuntimeError(
                                "Cold slow_start did not enter memory lookup; inspect report"
                            )


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
