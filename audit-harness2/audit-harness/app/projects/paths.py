"""Resolve a repository path and keep it inside the configured root."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.core.exceptions import InvalidInputError


def resolve_repo(repo: str, root: Path, protected=()) -> Path:
    """Return the absolute repository path, rejecting escapes and non-git dirs."""
    if root is None:
        raise InvalidInputError("audit_repo_root is required")
    root_path = Path(root).expanduser().resolve()
    candidate = Path(repo).expanduser().resolve()
    try:
        candidate.relative_to(root_path)
    except ValueError as exc:
        raise InvalidInputError("repo must stay inside audit_repo_root") from exc
    if not candidate.is_dir() or not (candidate / ".git").exists():
        raise InvalidInputError("repo must be an existing local Git repository")
    from app.security.paths import validate_git_metadata, validate_tree

    try:
        validate_tree(candidate, protected)
        validate_git_metadata(candidate)
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from None
    return candidate


def normalize_remote(value: str) -> str:
    """Drop wrapping differences that do not change the remote identity."""
    text = value.strip().rstrip("/")
    if text.endswith(".git"):
        text = text[: -len(".git")]
    return text


def read_git_identity(repo: Path) -> tuple[str | None, list[str]]:
    """Read origin, when present, and the sorted root commits."""
    remote = _git(repo, "remote", "get-url", "origin", required=False)
    roots = _git(repo, "rev-list", "--max-parents=0", "HEAD", required=True)
    root_commits = sorted({line.strip() for line in roots.splitlines() if line.strip()})
    if not root_commits:
        raise InvalidInputError("repo has no root commit")
    normalized = normalize_remote(remote) if remote else None
    return normalized or None, root_commits


def _git(repo: Path, *args: str, required: bool) -> str:
    from app.security.paths import git_environment, safe_git_args, validate_git_metadata

    validate_git_metadata(repo)
    completed = subprocess.run(
        safe_git_args(*args),
        env=git_environment(),
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        if required:
            message = completed.stderr.strip() or completed.stdout.strip()
            raise InvalidInputError(f"git {' '.join(args)} failed: {message}")
        return ""
    return completed.stdout.strip()
