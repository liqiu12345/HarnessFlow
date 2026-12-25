"""Explicitly public, sanitized artifacts; registration alone is not authorization."""

from pathlib import Path

from app.environments.security import Redactor
from app.security.files import SecurityError, inside

PUBLIC_TYPES = {
    "report_json",
    "report_markdown",
    "api_document_markdown",
    "input_patch",
    "api_schema_json",
    "acceptance_suite_json",
    "acceptance_result_json",
    "code_review_result_json",
    "code_review_report_markdown",
    "environment_result_json",
    "environment_resources_json",
    "execution_events_jsonl",
    "llm_call_traces_jsonl",
}


def redactor_for(settings, configuration=None):
    refs = {name: name for name in settings.environment_allowed_credentials}
    import os

    values = [os.environ[name] for name in refs if os.environ.get(name)]
    from app.security.credentials import secret_values

    values.extend(secret_values(settings.local_access_root))
    try:
        from app.security.access import LocalAccess

        values.append(LocalAccess(settings.local_access_root).token())
    except (OSError, ValueError, KeyError):
        pass
    return Redactor(values)


def public_path(settings, job, artifact):
    if artifact.artifact_type not in PUBLIC_TYPES:
        raise SecurityError("internal control artifacts are not downloadable")
    root = settings.workspace_root / job.id
    candidate = inside(root, Path(artifact.path).expanduser())
    if "workspace" in candidate.relative_to(root.resolve()).parts:
        raise SecurityError("project workspace is not a public evidence source")
    # No public artifact can be a link or a private controller input.
    if candidate.parent.name == "audit-input" and candidate.name not in {
        "api_schema.json",
        "acceptance_suite.json",
        "environment-result.json",
        "environment-resources.json",
    }:
        raise SecurityError("private runtime input is not a public artifact")
    if not candidate.is_file() or candidate.stat().st_nlink != 1:
        raise SecurityError("invalid public artifact file")
    return candidate


def public_content(settings, job, artifact):
    path = public_path(settings, job, artifact)
    if path.stat().st_size > 16_000_000:
        raise SecurityError("artifact exceeds the public read limit")
    return redactor_for(settings).clean(path.read_text(encoding="utf-8", errors="replace"))


def export_mock_trace(settings, attempt, source):
    """Publish only the isolated gateway's trace, after its container has stopped."""
    import os
    import stat

    from app.security.files import private_directory, write_private

    source = inside(attempt.directory, source)
    if not source.exists():
        return 0
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_size > 16_000_000
        ):
            raise SecurityError("invalid gateway trace output")
        with os.fdopen(fd, "r", closefd=False) as stream:
            content = redactor_for(settings).clean(stream.read())
    finally:
        os.close(fd)
    from app.execution.context import job_directory

    root = private_directory(job_directory(settings, attempt.reference["audit_id"]))
    write_private(root / "llm-call-traces.jsonl", content.encode())
    return len(content.splitlines())
