"""One boundary between selected audit inputs and derived project outputs."""

import shlex
from pathlib import Path

OUTPUT_DIRS = {"reports", "runs", "logs", "artifacts", "cache"}
CONFIG = ".audit-harness/project.json"
SUITE = ".audit-harness/tests/api-acceptance.json"


def is_output(name):
    parts = Path(name).parts
    return any(
        part == ".audit-harness" and i + 1 < len(parts) and parts[i + 1] in OUTPUT_DIRS
        for i, part in enumerate(parts)
    )


def is_material(name):
    return ".audit-harness" in Path(name).parts


def command_materials(commands):
    names = set()
    for command in commands:
        for token in shlex.split(command):
            if is_material(token) and not any(c in token for c in " ;|&\n"):
                names.add(token)
    return names


def selected_materials(repo, config_path=CONFIG, config=None, extra_inputs=()):
    from app.projects.onboarding import load_config
    from app.schemas.audit import ProjectConfigInput

    if is_output(config_path):
        raise ValueError("运行产物不能作为接入配置")
    cfg = (
        ProjectConfigInput.model_validate(config)
        if config is not None
        else load_config(repo, config_path)
    )
    # These are the supported, explicit three-layer memory inputs, not recursive reads.
    names = {
        config_path,
        SUITE,
        ".audit-harness/PROJECT.md",
        ".audit-harness/KNOWN_ISSUES.md",
        ".audit-harness/MOCK_RULES.json",
    }
    names.update(extra_inputs)
    if cfg:
        names.update(cfg.input_files)
        names.update(cfg.env_files)
        if cfg.acceptance:
            names.discard(SUITE)
            names.add(cfg.acceptance.suite)
            if cfg.acceptance.document:
                names.add(cfg.acceptance.document)
        if cfg.dependency:
            names.add(cfg.dependency.manifest)
        if cfg.environment and cfg.environment.compose and cfg.environment.compose.file:
            names.add(cfg.environment.compose.file)
        commands = cfg.setup_commands + [c.command for c in cfg.checks or []]
        if cfg.startup:
            commands.append(cfg.startup.command)
        names.update(command_materials(commands))
    if any(is_output(name) for name in names):
        raise ValueError("报告和运行产物不能作为审计输入；请引用独立的配置或接口说明")
    return {str(Path(name)) for name in names}


def allowed_input(name, materials):
    name = str(Path(name))
    if is_output(name):
        return False
    return (
        not is_material(name)
        or name in materials
        or any(ref.startswith(name.rstrip("/") + "/") for ref in materials)
    )


def filter_patch(patch):
    """Remove generated-output sections even from caller-supplied, tracked diffs."""
    if not patch:
        return patch
    sections, current = [], []
    for line in patch.splitlines(keepends=True):
        if current and (
            line.startswith("diff --git ")
            or line.startswith("--- ")
            and not current[0].startswith("diff --git ")
        ):
            sections.append(current)
            current = []
        current.append(line)
    if current:
        sections.append(current)
    kept = []
    for section in sections:
        if section[0].startswith("diff --git "):
            fields = shlex.split(section[0])
            if len(fields) >= 4 and any(is_output(p[2:]) for p in fields[2:4]):
                continue
        else:
            headers = [
                line[4:].split("\t", 1)[0].strip()
                for line in section[:2]
                if line.startswith(("--- ", "+++ "))
            ]
            if any(
                is_output(name[2:] if name.startswith(("a/", "b/")) else name) for name in headers
            ):
                continue
        kept.extend(section)
    return "".join(kept)


def prune_outputs(root, materials):
    """Also protect legacy checkout/copy paths that can recreate tracked reports."""
    import os
    import shutil

    for directory, folders, files in os.walk(root, topdown=True, followlinks=False):
        folders[:] = [n for n in folders if n != ".git"]
        for name in [*folders, *files]:
            path = Path(directory) / name
            relative = str(path.relative_to(root))
            if allowed_input(relative, materials):
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            if name in folders:
                folders.remove(name)
