from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

settings = get_settings()
engine = create_async_engine(settings.database_url)
if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine.sync_engine, "connect")
    def configure_sqlite(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA busy_timeout=3000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db() -> None:
    from app.db.base import Base
    from app.models import (  # noqa: F401
        audit_artifact,
        audit_job,
        audit_step,
        cross_recovery_candidate,
        cross_recovery_experience,
        finding_disposition,
        gate_policy,
        project_recovery_memory,
        recovery_outcome,
        registered_project,
    )

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

        def check_schema(sync_connection):
            from sqlalchemy import inspect

            columns = {item["name"] for item in inspect(sync_connection).get_columns("audit_jobs")}
            if not {"request_json", "execution_id", "cleanup"} <= columns:
                raise RuntimeError("database upgrade required: run alembic upgrade head")

        await connection.run_sync(check_schema)
