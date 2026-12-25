"""Repository data must not become host commands or protected-file reads."""

import configparser
import os
import stat
from pathlib import Path

from app.security.files import SecurityError

IGNORED = {".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}


def safe_git_args(*args):
    if args and args[0] in {"diff", "show"}:
        args = (args[0], "--no-ext-diff", "--no-textconv", *args[1:])
    return [
        "git",
        "--no-optional-locks",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.attributesFile=/dev/null",
        "-c",
        "diff.external=",
        *args,
    ]


def git_environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_PAGER="cat",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def validate_git_metadata(root):
    git = Path(root) / ".git"
    if not git.is_dir() or git.is_symlink():
        raise SecurityError("only repositories with an in-tree Git directory are supported")
    for path in git.rglob("*"):
        if path.is_symlink():
            raise SecurityError("Git metadata symbolic links are not supported")
    if (git / "objects/info/alternates").exists() or (git / "commondir").exists():
        raise SecurityError("external Git object directories are not supported")
    config = git / "config"
    if config.exists():
        parser = configparser.RawConfigParser(strict=False)
        parser.read_string(config.read_text())
        if any(section.lower().startswith("include") for section in parser.sections()):
            raise SecurityError("Git configuration includes are not allowed")


def validate_tree(root, protected=()):
    root = Path(root).resolve()
    for path in protected:
        target = Path(path).resolve()
        if root.is_relative_to(target) or target.is_relative_to(root):
            raise SecurityError("repository overlaps protected instance data")
    for directory, folders, files in os.walk(root, followlinks=False):
        from app.projects.input_policy import is_output

        folders[:] = [
            name
            for name in folders
            if name not in IGNORED and not is_output(Path(directory).relative_to(root) / name)
        ]
        for name in [*folders, *files]:
            if is_output(Path(directory).relative_to(root) / name):
                continue
            path = Path(directory) / name
            if path.is_symlink():
                if not path.resolve().is_relative_to(root):
                    raise SecurityError("repository symbolic link escapes its root")
            elif not (path.is_dir() or stat.S_ISREG(path.stat().st_mode)):
                raise SecurityError("special files are not valid repository inputs")
