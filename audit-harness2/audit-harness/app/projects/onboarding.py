"""Shared project discovery, bounded material reads, and atomic local configuration."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.schemas.audit import ProjectConfigInput
from app.security.files import inside
from app.security.paths import git_environment, safe_git_args, validate_git_metadata

CONFIG = ".audit-harness/project.json"
SUITE = ".audit-harness/tests/api-acceptance.json"


def git(repo, *args, check=True, binary=False, env=None):
    environment = env or git_environment()
    environment = {
        k: v
        for k, v in environment.items()
        if k
        in {
            "PATH",
            "HOME",
            "LANG",
            "LC_ALL",
            "TMPDIR",
            "GIT_CONFIG_NOSYSTEM",
            "GIT_CONFIG_GLOBAL",
            "GIT_PAGER",
            "GIT_TERMINAL_PROMPT",
            "GIT_LITERAL_PATHSPECS",
        }
    }
    result = subprocess.run(
        safe_git_args(*args),
        cwd=repo,
        env=environment,
        capture_output=True,
        check=False,
    )
    if check and result.returncode:
        raise ValueError("Git 操作失败：" + result.stderr.decode(errors="replace")[:500])
    return result.stdout if binary else result.stdout.decode().strip()


def discover(path=None):
    start = Path(path or Path.cwd()).expanduser().resolve()
    for directory in (start, *start.parents):
        if (directory / ".git").exists():
            validate_git_metadata(directory)
            git(directory, "rev-parse", "--verify", "HEAD")
            return directory
    raise ValueError("当前目录不属于已提交的 Git 仓库；请先建立初始提交")


def read_text(repo, name, limit=200000):
    from app.projects.input_policy import is_output

    if is_output(name):
        raise ValueError("报告和运行产物不能作为本次审计材料")
    path = inside(Path(repo), Path(repo) / name)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"材料不存在或超过大小限制：{name}")
    return path.read_text(encoding="utf-8")


def load_config(repo, name=CONFIG):
    path = inside(Path(repo), Path(repo) / name)
    if not path.exists():
        return None
    return ProjectConfigInput.model_validate_json(read_text(repo, name))


def atomic_json(repo, name, value):
    atomic_text(repo, name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def atomic_text(repo, name, data):
    path = inside(Path(repo), Path(repo) / name)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Recheck after creating parents; an existing symbolic-link directory is forbidden.
    inside(Path(repo), path)
    fd, temporary = tempfile.mkstemp(prefix=".candidate-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def tool_checks():
    return {"git": bool(shutil.which("git")), "docker": bool(shutil.which("docker"))}
