import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.exceptions import InvalidInputError
from app.db.base import Base
from app.models import (  # noqa: F401
    audit_artifact,
    audit_job,
    audit_step,
    finding_disposition,
    gate_policy,
    registered_project,
)
from app.services.project_service import ProjectService


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def make_repo(path: Path, message: str = "initial") -> None:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "audit@example.com")
    _git(path, "config", "user.name", "Audit Test")
    (path / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", message)


@pytest.mark.asyncio
async def test_registry_accepts_another_directory_of_the_same_repo(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    original = root / "original"
    make_repo(original)
    copy = root / "copy"
    shutil.copytree(original, copy)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        audit_repo_root=root,
    )
    async with session_factory() as session:
        service = ProjectService(session, settings)
        project = await service.register(name="demo", repo=str(original))
        verified = await service.verify_checkout(project.project_id, str(copy))
    assert verified.project_id == project.project_id
    assert verified.last_path == str(copy.resolve())
    await engine.dispose()


@pytest.mark.asyncio
async def test_registry_rejects_paths_outside_the_root_and_identity_mismatches(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "inside"
    make_repo(inside)
    outside = tmp_path / "outside"
    make_repo(outside, message="other")
    linked = root / "linked"
    linked.symlink_to(outside, target_is_directory=True)
    other = root / "other"
    make_repo(other, message="different")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        audit_repo_root=root,
    )
    async with session_factory() as session:
        service = ProjectService(session, settings)
        project = await service.register(name="demo", repo=str(inside))
        with pytest.raises(InvalidInputError):
            await service.register(name="outside", repo=str(outside))
        with pytest.raises(InvalidInputError):
            await service.verify_checkout(project.project_id, str(linked))
        with pytest.raises(InvalidInputError):
            await service.verify_checkout(project.project_id, str(other))
        fresh = await service.get(project.project_id)
    assert fresh.last_path == str(inside.resolve())
    await engine.dispose()
