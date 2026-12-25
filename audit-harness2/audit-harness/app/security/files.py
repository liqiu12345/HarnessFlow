"""Private, non-symlink files owned by the current local instance."""

import json
import os
import stat
from pathlib import Path


class SecurityError(ValueError):
    pass


def private_directory(path: Path) -> Path:
    path = Path(path).absolute()
    for parent in [*reversed(path.parents), path]:
        if parent.is_symlink():
            raise SecurityError("protected directory contains a symbolic link")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise SecurityError("protected directory has a different owner")
    path.chmod(0o700)
    return path


def read_private(path: Path, *, limit=8_000_000) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > limit
        ):
            raise SecurityError("invalid protected file owner, type, size or permissions")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(fd)


def write_private(path: Path, value, *, mode=0o600, exclusive=False):
    data = (
        value
        if isinstance(value, bytes)
        else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_EXCL if exclusive else 0)
    fd = os.open(path, flags, mode)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise SecurityError("invalid protected output file")
        os.ftruncate(fd, 0)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
    finally:
        os.close(fd)


def inside(root: Path, path: Path) -> Path:
    root = root.resolve()
    candidate = Path(path).absolute()
    if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
        raise SecurityError("file escapes the allowed directory")
    relative = candidate.relative_to(root)
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise SecurityError("symbolic link is not an allowed file path")
    return candidate
