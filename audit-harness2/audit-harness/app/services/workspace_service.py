"""Workspace preparation for audited repositories."""

import asyncio
import logging
import shutil
from pathlib import Path

from app.core.config import Settings
from app.core.error_codes import ErrorCode
from app.core.exceptions import WorkspaceError
from app.execution.context import job_directory
from app.projects.input_policy import filter_patch, prune_outputs, selected_materials
from app.projects.paths import resolve_repo
from app.security.paths import (
    IGNORED,
    git_environment,
    safe_git_args,
    validate_git_metadata,
    validate_tree,
)


class WorkspaceService:
    """Create or reuse per-audit working directories."""

    def __init__(self, settings: Settings):
        self.settings = settings

    async def prepare(
        self,
        *,
        audit_id: str,
        repo: str,
        audit_mode: str,
        base_commit: str | None,
        patch: str | None,
        snapshot_ref: str | None = None,
        config_path: str = ".audit-harness/project.json",
    ) -> tuple[Path, Path]:
        """Prepare the repo snapshot and audit-input directory for one audit."""
        logger = logging.getLogger("audit_harness.workspace")
        if snapshot_ref:
            import json

            from app.projects.snapshot import SnapshotStore
            from app.security.files import read_private

            store = SnapshotStore(self.settings)
            source = store.source(snapshot_ref)
            manifest = json.loads(read_private(store.root / snapshot_ref / "manifest.json"))

            root = job_directory(self.settings, audit_id)
            workspace, audit_input = root / "workspace", root / "audit-input"
            await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
            if not workspace.exists():
                await asyncio.to_thread(shutil.copytree, source, workspace)
            await asyncio.to_thread(prune_outputs, workspace, set(manifest["audit_material_files"]))
            await asyncio.to_thread(audit_input.mkdir, parents=True, exist_ok=True)
            if patch:
                await asyncio.to_thread((root / "input.patch").write_text, patch)
            return workspace, audit_input
        source = Path(repo).expanduser().resolve()
        if self.settings.audit_repo_root is not None:
            source = resolve_repo(
                repo,
                self.settings.audit_repo_root,
                protected=(
                    self.settings.local_access_root,
                    self.settings.evidence_root,
                    self.settings.workspace_root,
                ),
            )
        logger.info(
            "WORKSPACE_PREPARE_START | audit_id=%s | mode=%s | repo=%s",
            audit_id,
            audit_mode,
            source,
        )
        if not source.is_dir() or not (source / ".git").exists():
            raise WorkspaceError("repo must be an existing local Git repository")

        validate_tree(
            source,
            (
                self.settings.local_access_root,
                self.settings.evidence_root,
                self.settings.workspace_root,
            ),
        )
        validate_git_metadata(source)
        from app.security.evidence import checked_id

        checked_id(audit_id)
        job_root = job_directory(self.settings, audit_id)
        workspace = job_root / "workspace"
        audit_input = job_root / "audit-input"
        await asyncio.to_thread(job_root.mkdir, parents=True, exist_ok=True)
        if workspace.exists() and (workspace / ".git").exists():
            await asyncio.to_thread(
                prune_outputs, workspace, selected_materials(workspace, config_path)
            )
            validate_tree(workspace)
            validate_git_metadata(workspace)
            shutil.rmtree(workspace / ".git/hooks", ignore_errors=True)
            (workspace / ".git/config").write_text(
                "[core]\nrepositoryformatversion = 0\nbare = false\n"
            )
            # Resume path: keep the existing workspace so a restarted task can
            # continue without failing on copytree or reapplying a patch.
            await asyncio.to_thread(audit_input.mkdir, parents=True, exist_ok=True)
            logger.info(
                "WORKSPACE_PREPARE_REUSE | audit_id=%s | workspace=%s",
                audit_id,
                workspace,
            )
            return workspace, audit_input
        await asyncio.to_thread(
            shutil.copytree,
            source,
            workspace,
            symlinks=True,
            ignore=shutil.ignore_patterns(*IGNORED),
        )
        # Never run copied hooks, filters or local Git configuration on the host.
        shutil.rmtree(workspace / ".git/hooks", ignore_errors=True)
        (workspace / ".git/config").write_text(
            "[core]\nrepositoryformatversion = 0\nbare = false\n"
        )
        await asyncio.to_thread(audit_input.mkdir, parents=True, exist_ok=True)

        if audit_mode == "change":
            patch = filter_patch(patch)
            if not base_commit or not patch:
                raise WorkspaceError("change mode requires both base_commit and patch")
            await self._git(workspace, "checkout", "--detach", base_commit)
            patch_path = job_root / "input.patch"
            await asyncio.to_thread(patch_path.write_text, patch, encoding="utf-8")
            try:
                # Validate before applying so malformed patches fail with a clear
                # PATCH_APPLY_ERROR instead of leaving a half-applied workspace.
                await self._git_with_stdin(workspace, patch, "apply", "--check", "-")
                await self._git_with_stdin(workspace, patch, "apply", "-")
            except WorkspaceError as exc:
                raise WorkspaceError(
                    str(exc),
                    error=ErrorCode.PATCH_APPLY_ERROR,
                    context={"audit_id": audit_id, "base_commit": base_commit},
                ) from exc
        elif base_commit is not None or patch is not None:
            raise WorkspaceError("full mode requires base_commit and patch to be omitted")

        await asyncio.to_thread(
            prune_outputs, workspace, selected_materials(workspace, config_path)
        )
        validate_tree(workspace)
        logger.info(
            "WORKSPACE_PREPARE_DONE | audit_id=%s | workspace=%s",
            audit_id,
            workspace,
        )
        return workspace, audit_input

    async def _git(self, cwd: Path, *args: str) -> None:
        """Run a git command and normalize failures as WorkspaceError."""
        process = await asyncio.create_subprocess_exec(
            *safe_git_args(*args),
            env=git_environment(),
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            message = stderr.decode(errors="replace") or stdout.decode(errors="replace")
            raise WorkspaceError(f"git {' '.join(args)} failed: {message.strip()}")

    async def _git_with_stdin(self, cwd: Path, value: str, *args: str) -> None:
        """Run a git command that receives stdin, used for patch application."""
        process = await asyncio.create_subprocess_exec(
            *safe_git_args(*args),
            env=git_environment(),
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate(value.encode("utf-8"))
        if process.returncode != 0:
            message = stderr.decode(errors="replace") or stdout.decode(errors="replace")
            raise WorkspaceError(f"git {' '.join(args)} failed: {message.strip()}")
