"""Controller-owned input snapshots fixed before a job becomes queued."""

import hashlib
import shutil
import uuid
from pathlib import Path

from app.projects.input_policy import (
    CONFIG,
    allowed_input,
    command_materials,
    filter_patch,
    is_material,
    is_output,
    prune_outputs,
    selected_materials,
)
from app.projects.onboarding import digest, git
from app.security.files import SecurityError, inside, private_directory, read_private, write_private
from app.security.paths import IGNORED, git_environment, validate_git_metadata, validate_tree

MAX_BYTES = 128 * 1024 * 1024


def _allowed(name):
    return not is_output(name) and not any(
        part in IGNORED or part == ".git" or part.startswith(".candidate-")
        for part in Path(name).parts
    )


def _names(repo, *args):
    return [name.decode() for name in git(repo, *args, binary=True).split(b"\0") if name]


def plan(
    repo,
    *,
    scope="full",
    branch=None,
    commit=None,
    include_untracked=False,
    allow_dirty=False,
    config_path=CONFIG,
    config=None,
    extra_inputs=(),
):
    repo = Path(repo).resolve()
    validate_git_metadata(repo)
    validate_tree(repo)
    head = git(repo, "rev-parse", "HEAD")
    target = (
        git(repo, "rev-parse", "--verify", "--end-of-options", branch + "^{commit}")
        if scope == "branch" and branch
        else None
    )
    base = git(repo, "merge-base", "HEAD", target) if target else head
    start = None
    if scope == "commit":
        if not commit:
            raise ValueError("提交范围审计需要指定起始提交")
        start = git(repo, "rev-parse", "--verify", "--end-of-options", commit + "^{commit}")
        try:
            ancestor = git(repo, "merge-base", "HEAD", start)
        except ValueError:
            ancestor = None
        if ancestor != start:
            raise ValueError("指定提交不在当前 HEAD 的历史中，请选择当前版本的历史提交")
        headers = git(repo, "cat-file", "-p", start).split("\n\n", 1)[0]
        parents = [line.split()[1] for line in headers.splitlines() if line.startswith("parent ")]
        # First parent defines the change introduced by a merge. Root commits
        # compare against the empty tree (computed for the repository hash format).
        base = parents[0] if parents else git(repo, "hash-object", "-t", "tree", "/dev/null")
        if parents:
            try:
                git(repo, "cat-file", "-e", base + "^{commit}")
            except ValueError:
                raise ValueError("起始提交的父版本不在本地，请先补全 Git 历史后重试") from None
    if scope == "branch" and not branch:
        raise ValueError("分支审计需要 --base 或 comparison_branch")
    materials = selected_materials(repo, config_path, config, extra_inputs)
    changed = [n for n in _names(repo, "diff", "--name-only", "-z", "HEAD") if _allowed(n)]
    untracked = [
        n for n in _names(repo, "ls-files", "--others", "--exclude-standard", "-z") if _allowed(n)
    ]

    def material(name):
        return is_material(name)

    if scope == "branch" and not allow_dirty and any(not material(n) for n in changed + untracked):
        raise ValueError(
            "分支审计存在未提交改动；使用 --allow-dirty 明确只审已提交代码，或选 --worktree"
        )
    tree = git(repo, "ls-tree", "-rz", "HEAD", binary=True)
    tracked = {}
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, _ = metadata.decode().split()
        name = name.decode()
        if _allowed(name) and allowed_input(name, materials):
            if kind != "blob" or mode == "120000":
                raise ValueError(f"本轮不支持子模块或符号链接：{name}")
            tracked[name] = mode
    chosen = set(tracked)
    if scope not in {"branch", "commit"} and include_untracked:
        chosen.update(n for n in untracked if _allowed(n) and allowed_input(n, materials))
    # Configuration and suite files are explicit audit materials, not forgotten
    # untracked source files. Their current versions are recorded separately.
    audit_files = {n for n in materials if _allowed(n) and (repo / n).is_file()}
    chosen.update(audit_files)
    if scope in {"branch", "commit"}:
        paths = sorted(
            n
            for n in set(tracked) | set(_names(repo, "ls-tree", "-rz", "--name-only", base))
            if _allowed(n) and not material(n)
        )
        stats = git(repo, "diff", "--numstat", base, head, "--", *paths) if paths else ""
        if any(line.startswith("-\t-\t") for line in stats.splitlines()):
            raise ValueError("本轮不支持已提交范围中的二进制变更")
    files, modes, total = {}, {}, 0
    for name in sorted(chosen):
        path = inside(repo, repo / name)
        if scope in {"branch", "commit"} and name in tracked and not material(name):
            data = git(repo, "show", f"{head}:{name}", binary=True)
            mode = tracked[name]
        else:
            if not path.exists():
                continue
            if not path.is_file():
                raise ValueError(f"不支持的输入文件：{name}")
            if path.stat().st_size > MAX_BYTES - total:
                raise ValueError(f"项目超过 {MAX_BYTES // (1024 * 1024)} MiB 输入上限")
            data = path.read_bytes()
            mode = "100755" if path.stat().st_mode & 0o111 else "100644"
        total += len(data)
        if total > MAX_BYTES or len(files) >= 5000:
            raise ValueError(f"项目超过本轮 {MAX_BYTES // (1024 * 1024)} MiB / 5000 文件的输入上限")
        if (
            scope not in {"branch", "commit"}
            and b"\0" in data
            and (name in changed or name in untracked)
        ):
            raise ValueError(f"本轮不支持变更中的二进制文件：{name}")
        files[name], modes[name] = data, mode
    changes = (
        _names(repo, "diff", "--name-only", "-z", base, head)
        if scope in {"branch", "commit"}
        else changed + (untracked if include_untracked else [])
    )
    manifest = {
        "changed_paths": sorted(n for n in set(changes) if _allowed(n) and not material(n)),
        "comparison_paths": sorted(
            n
            for n in (
                set(tracked)
                | set(files)
                | (
                    set(_names(repo, "ls-tree", "-rz", "--name-only", base))
                    if scope in {"branch", "commit"}
                    else set()
                )
            )
            if _allowed(n) and not material(n)
        ),
        "scope": scope,
        "head": head,
        "base_commit": base,
        "start_commit": start,
        "files": {
            n: {"sha256": hashlib.sha256(v).hexdigest(), "mode": modes[n]} for n, v in files.items()
        },
        "excluded_untracked": [n for n in untracked if n not in files and not material(n)],
        "audit_material_files": [n for n in files if material(n)],
    }
    manifest["digest"] = digest(manifest)
    return manifest, files


class SnapshotStore:
    def __init__(self, settings):
        self.settings = settings
        self.root = settings.workspace_root.parent / "inputs"

    def freeze(self, request):
        repo = Path(request.repo).resolve()
        scope = request.source_scope
        extra = set(request.env_files)
        if request.dependency:
            extra.add(request.dependency.manifest)
        if request.environment and request.environment.compose and request.environment.compose.file:
            extra.add(request.environment.compose.file)
        extra.update(
            command_materials([request.startup_command] if request.startup_command else [])
        )
        if scope:
            before, files = plan(
                repo,
                scope=scope,
                branch=request.comparison_branch,
                commit=request.comparison_commit,
                include_untracked=request.include_untracked,
                allow_dirty=request.allow_dirty,
                config_path=request.project_config,
                extra_inputs=extra,
            )
            if (
                request.expected_source_digest
                and before["digest"] != request.expected_source_digest
            ):
                raise ValueError("确认后项目内容已变化，请重新检查后提交")
        else:
            # Keep the old explicit patch protocol, freezing its inputs now.
            before, files = plan(
                repo, include_untracked=True, config_path=request.project_config, extra_inputs=extra
            )
        identifier = uuid.uuid4().hex
        root = private_directory(private_directory(self.root) / identifier)
        source = private_directory(root / "source")
        try:
            shutil.copytree(repo / ".git", source / ".git", ignore=shutil.ignore_patterns("hooks"))
            (source / ".git/config").write_text(
                "[core]\nrepositoryformatversion = 0\nbare = false\n"
            )
            if not scope and request.audit_mode == "change":
                request.patch = filter_patch(request.patch)
                git(source, "checkout", "--detach", "--force", request.base_commit)
                patch = root / "input.patch"
                patch.write_text(request.patch)
                git(source, "apply", "--check", str(patch))
                git(source, "apply", str(patch))
                prune_outputs(source, selected_materials(source, request.project_config))
            else:
                for name, data in files.items():
                    target = source / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    target.chmod(0o755 if before["files"][name]["mode"] == "100755" else 0o644)
                # Build a patch using only a private index and private object DB.
                env = {**git_environment(), "GIT_LITERAL_PATHSPECS": "1"}
                git(source, "read-tree", before["head"], env=env)
                git(source, "add", "--all", "--", ".", env=env)
                if scope in {"branch", "worktree", "commit"}:
                    if not before["comparison_paths"]:
                        raise ValueError("没有可审计的代码文件")
                    patch = git(
                        source,
                        "diff",
                        "--cached",
                        "--binary",
                        before["base_commit"],
                        "--",
                        *before["comparison_paths"],
                        binary=True,
                        env=env,
                    ).decode()
                    if not patch.strip():
                        raise ValueError("没有可审计的变更")
                    if len(patch) > self.settings.max_patch_chars:
                        raise ValueError("变更超过补丁大小上限")
                    request.base_commit, request.patch = before["base_commit"], patch
            git(source, "read-tree", before["head"])
            after, _ = plan(
                repo,
                scope=scope or "full",
                branch=request.comparison_branch,
                commit=request.comparison_commit,
                include_untracked=request.include_untracked if scope else True,
                allow_dirty=request.allow_dirty,
                config_path=request.project_config,
                extra_inputs=extra,
            )
            if before != after:
                raise ValueError("冻结期间源项目发生变化，请重新提交")
            if not scope and request.audit_mode == "change":
                before["files"] = {
                    str(p.relative_to(source)): {
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                        "mode": "100755" if p.stat().st_mode & 0o111 else "100644",
                    }
                    for p in source.rglob("*")
                    if p.is_file() and ".git" not in p.relative_to(source).parts
                }
            manifest = {
                **before,
                "config": request.project_config,
                "preparation": request.preparation_metadata,
            }
            write_private(root / "manifest.json", manifest, mode=0o400, exclusive=True)
            request.input_snapshot = identifier
            return manifest
        except BaseException:
            shutil.rmtree(root)
            raise

    def source(self, identifier):
        if (
            not identifier
            or len(identifier) != 32
            or any(c not in "0123456789abcdef" for c in identifier)
        ):
            raise SecurityError("invalid input snapshot identifier")
        root = inside(self.root, self.root / identifier)
        # Refuse missing or forged controller manifests.
        import json

        manifest = json.loads(read_private(root / "manifest.json"))
        source = inside(root, root / "source")
        for name, record in manifest["files"].items():
            path = inside(source, source / name)
            if (
                not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]
            ):
                # The legacy patch protocol has a different final file manifest,
                # populated by freeze after applying the caller's patch.
                raise SecurityError("frozen input content changed")
        return source
