"""One local supervisor, at most two isolated task runner processes."""

import argparse
import asyncio
import fcntl
import logging
import os
import signal
import sys
import time
import uuid

from sqlalchemy import update

from app.core.config import get_settings
from app.execution.context import Execution, current, instance_id
from app.execution.queue import TERMINAL, TaskQueue
from app.execution.resources import cleanup
from app.models.audit_job import AuditJob
from app.security.files import private_directory


async def stop_process(process):
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        await asyncio.wait_for(process.wait(), 1)
    except TimeoutError:
        os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
    except ProcessLookupError:
        await process.wait()


async def publish(factory, settings, audit_id, execution_id, cleanup_result):
    from app.models.audit_artifact import AuditArtifact
    from app.repositories.audit_repository import AuditRepository
    from app.security.artifacts import redactor_for
    from app.services.report_service import ReportService
    from app.utils.time import utc_now

    async with factory() as session:
        previous = await session.get(AuditJob, audit_id)
        previous_cleanup = dict(previous.cleanup or {}) if previous else {}
        cleanup_result = dict(cleanup_result)
        if "audit_outcome" in previous_cleanup:
            cleanup_result["audit_outcome"] = previous_cleanup["audit_outcome"]
        locked = await session.execute(
            update(AuditJob)
            .where(
                AuditJob.id == audit_id,
                AuditJob.execution_id == execution_id,
                AuditJob.worker_id.is_(None),
                AuditJob.status.in_(TERMINAL),
            )
            .values(cleanup=cleanup_result)
        )
        if locked.rowcount != 1:
            await session.rollback()
            return
        job = await AuditRepository(session).get(audit_id)
        root = private_directory(settings.workspace_root / audit_id / "executions" / execution_id)
        if cleanup_result.get("status") == "failed" and job.status == "passed":
            cleanup_result["audit_outcome"] = {
                "status": job.status,
                "passed": job.summary.get("passed"),
                "trusted_evidence": job.summary.get("trusted_evidence", {}),
            }
            job.status = "error"
            job.error_type = "ResourceCleanupError"
            job.error_message = "task resource cleanup failed"
        elif (
            cleanup_result.get("status") == "passed"
            and job.status == "error"
            and job.error_type == "ResourceCleanupError"
            and cleanup_result.get("audit_outcome", {}).get("status") == "passed"
        ):
            outcome = cleanup_result["audit_outcome"]
            job.status = outcome["status"]
            job.error_type = None
            job.error_message = None
            job.summary = {
                **job.summary,
                "passed": outcome["passed"],
                "trusted_evidence": outcome["trusted_evidence"],
            }
        job.cleanup = cleanup_result
        if job.status not in {"passed", "failed"}:
            summary = dict(job.summary)
            summary["passed"] = False
            summary["trusted_evidence"] = {
                **summary.get("trusted_evidence", {}),
                "state": "not_current",
                "reason": job.status,
            }
            job.summary = summary
        for step in job.steps:
            if step.status in {"running", "retrying"}:
                step.status = {"timed_out": "timeout"}.get(job.status, job.status)
                step.completed_at = utc_now()
                step.metadata_json = {
                    **(step.metadata_json or {}),
                    "stopped_by": job.status,
                    "execution_id": execution_id,
                }
        from app.memory.task_memory import TaskMemoryWriter

        TaskMemoryWriter(root).append(
            "task_terminal",
            audit_id=audit_id,
            execution_id=execution_id,
            stage=job.stage,
            status=job.status,
            cleanup=cleanup_result,
        )
        for kind, filename in (
            ("report_json", "report.json"),
            ("report_markdown", "report.md"),
            ("execution_events_jsonl", "execution-events.jsonl"),
        ):
            if not any(a.artifact_type == kind for a in job.artifacts):
                session.add(
                    AuditArtifact(
                        id=uuid.uuid4().hex,
                        audit_id=audit_id,
                        artifact_type=kind,
                        path=str(root / filename),
                        metadata_json={"execution_id": execution_id},
                        created_at=utc_now(),
                    )
                )
        await session.flush()
        job = await AuditRepository(session).get(audit_id)
        from app.analysis.narrative import publish_narrative
        from app.quality.readable import conclusion_snapshot, delivery_record

        report = ReportService().build(job)
        conclusion = delivery_record(report)
        job.summary = {**job.summary, **conclusion, "conclusion": conclusion_snapshot(report)}
        await session.commit()
        try:
            report = await publish_narrative(job, report, settings, session)
        except Exception:
            logging.getLogger(__name__).exception("analysis narrative failed")
        report = redactor_for(settings).clean(report)
        from app.services.project_report_export import export_project_report

        exported = await asyncio.to_thread(
            export_project_report, report, job.repo, ReportService().render_markdown
        )
        job.summary = {
            **job.summary,
            "report_export": exported,
            **conclusion,
        }
        report["report_export"] = exported
        ReportService().write(report, root / "report.json")
        ReportService().write_markdown(report, root / "report.md")
        await session.commit()


class Worker:
    def __init__(self, factory, settings):
        self.factory, self.settings = factory, settings
        self.queue = TaskQueue(factory, settings)
        self.worker_id = uuid.uuid4().hex
        self.stopping = asyncio.Event()
        self.active = set()
        self.executing = set()

    async def reap(self):
        await self.queue.expired()
        for audit_id in await self.queue.pending_cleanup():
            row = await self.queue.snapshot(audit_id)
            if row["execution_id"] in self.executing:
                continue
            # An orphan runner detects supervisor death itself. Kill only a PID whose
            # command still contains the exact platform-issued execution identity.
            if row["runner_pid"]:
                process = await asyncio.create_subprocess_exec(
                    "ps",
                    "-p",
                    str(row["runner_pid"]),
                    "-o",
                    "command=",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                command, _ = await process.communicate()
                if b"app.worker" in command and row["execution_id"].encode() in command:
                    try:
                        os.killpg(row["runner_pid"], signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            result = await cleanup(self.settings, row["execution_id"], request=row["request_json"])
            await publish(self.factory, self.settings, audit_id, row["execution_id"], result)

    async def execute(self, execution):
        row = await self.queue.snapshot(execution.audit_id)
        root = private_directory(
            self.settings.workspace_root
            / execution.audit_id
            / "executions"
            / execution.execution_id
        )
        log = (root / "runner.log").open("wb")
        process = None
        status = "error"
        started = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.worker",
                "--run",
                execution.audit_id,
                execution.execution_id,
                execution.worker_id,
                str(execution.version),
                str(os.getpid()),
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
            while True:
                row = await self.queue.snapshot(execution.audit_id)
                if row["cancel_requested"]:
                    status = "cancelled"
                    break
                if self.stopping.is_set():
                    status = "interrupted"
                    break
                if time.monotonic() - started >= self.settings.worker_task_timeout_seconds:
                    status = "timed_out"
                    break
                if process.returncode is not None:
                    status = row["status"] if row["status"] in TERMINAL else "error"
                    break
                if not await self.queue.heartbeat(execution, process.pid):
                    status = "interrupted"
                    break
                await asyncio.sleep(self.settings.worker_heartbeat_seconds)
        finally:
            # Revoke first: late ORM commits are rejected before the process stops.
            owned = await self.queue.finish(execution, status)
            if process:
                await stop_process(process)
            log.close()
            if owned:
                result = await cleanup(
                    self.settings, execution.execution_id, request=row["request_json"]
                )
                await publish(
                    self.factory, self.settings, execution.audit_id, execution.execution_id, result
                )

    async def serve(self):
        if self.settings.worker_lease_seconds <= 2 * self.settings.worker_heartbeat_seconds:
            raise ValueError("worker lease must exceed two heartbeat intervals")
        root = private_directory(self.settings.local_access_root)
        fd = os.open(root / "worker.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("a Worker is already running for this local instance") from None
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, self.stopping.set)
            while not self.stopping.is_set():
                await self.reap()
                while len(self.active) < self.settings.worker_concurrency:
                    execution = await self.queue.claim(self.worker_id)
                    if execution is None:
                        break
                    task = asyncio.create_task(self.execute(execution))
                    self.active.add(task)
                    self.executing.add(execution.execution_id)

                    def completed(finished, identity=execution.execution_id):
                        self.active.discard(finished)
                        self.executing.discard(identity)
                        if not finished.cancelled() and finished.exception():
                            import logging

                            logging.getLogger(__name__).error(
                                "TASK_SUPERVISOR_ERROR | execution=%s | error=%s",
                                identity,
                                type(finished.exception()).__name__,
                            )

                    task.add_done_callback(completed)
                await asyncio.sleep(self.settings.worker_poll_seconds)
            await asyncio.gather(*self.active, return_exceptions=True)
        finally:
            os.close(fd)


async def run_child(args, factory, settings):
    import threading

    from app.dependencies import build_audit_service
    from app.schemas.audit import AuditCreateRequest

    audit_id, execution_id, worker_id, version, parent = args
    execution = Execution(
        audit_id,
        execution_id,
        worker_id,
        int(version),
        instance_id(settings),
        task_timeout_seconds=settings.worker_task_timeout_seconds,
    )
    current.set(execution)

    def watch_parent():
        while True:
            if os.getppid() != int(parent):
                os.killpg(os.getpid(), signal.SIGKILL)
            time.sleep(0.5)

    threading.Thread(target=watch_parent, daemon=True).start()
    async with factory() as session:
        session.info["audit_execution"] = execution
        job = await session.get(AuditJob, audit_id)
        if job is None or job.execution_id != execution_id:
            raise RuntimeError("unknown task execution")
        request = AuditCreateRequest.model_validate(job.request_json)
        await session.rollback()  # Never hold a read transaction across external work.
        await build_audit_service(session, settings).run(audit_id, request)


def main(argv=None):
    from app.db.session import async_session_factory, init_db

    parser = argparse.ArgumentParser()
    parser.add_argument("--run", nargs=5, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    settings = get_settings()

    async def start():
        await init_db()
        if args.run:
            await run_child(args.run, async_session_factory, settings)
        else:
            await Worker(async_session_factory, settings).serve()

    asyncio.run(start())


if __name__ == "__main__":
    main()
