"""Project-first CLI contracts, immutable inputs, and shared suite preparation."""

import json
import subprocess

import pytest

from app.api_testing.suite_validator import validate_suite
from app.cli.main import main
from app.cli.project_commands import conclusion_code
from app.core.config import Settings
from app.projects.onboarding import atomic_json, discover, git, load_config
from app.projects.snapshot import SnapshotStore, plan
from app.schemas.audit import AuditCreateRequest
from app.services.preparation_service import PreparationService


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
    (root / "app.py").write_text("value = 1\n")
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "initial"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return root


@pytest.fixture
def suite():
    return {
        "id": "fixed",
        "tests": [
            {
                "id": "health",
                "name": "health",
                "method": "GET",
                "path": "/health",
                "expected_status": 200,
                "category": "happy_path",
                "assertions": [{"path": "status", "operator": "equals", "expected": "ok"}],
            }
        ],
    }


def config(repo, suite):
    atomic_json(
        repo,
        ".audit-harness/project.json",
        {
            "version": 1,
            "startup": {"command": "python app.py", "port": 8000},
            "environment": {"mode": "temporary"},
            "acceptance": {"suite": ".audit-harness/tests/api-acceptance.json"},
        },
    )
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)


class Client:
    def __init__(self):
        self.payloads = []

    def register_project(self, repo):
        return {"project_id": repo.name}

    def create_audit(self, payload):
        self.payloads.append(payload)
        return {"audit_id": "task", "status": "queued"}

    def latest(self, project):
        return {"audit_id": None}


def test_invalid_evidence_summary_does_not_look_like_ten_failed_interfaces():
    from app.cli.project_commands import _result_summary

    summary = _result_summary(
        {
            "audit_id": "a",
            "status": "error",
            "api_validation": {
                "executed": False,
                "generated_tests": 10,
                "passed_tests": 0,
                "failed_tests": 0,
            },
        }
    )
    assert "未取得有效结果" in summary
    assert "0/10" not in summary
    skipped = _result_summary(
        {
            "api_validation": {
                "executed": True,
                "generated_tests": 10,
                "passed_tests": 6,
                "failed_tests": 0,
                "skipped_tests": 4,
            }
        }
    )
    assert "通过 6，失败 0，未执行 4" in skipped


def request(repo, suite, scope="full", **values):
    return AuditCreateRequest(
        repo=str(repo),
        project_id="project",
        requester_id="test",
        llm_policy="disabled",
        audit_mode="full" if scope == "full" else "change",
        source_scope=scope,
        acceptance_suite=suite,
        **values,
    )


def test_init_existing_suite_from_subdirectory_and_no_document(repo, suite, monkeypatch, capsys):
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)
    sub = repo / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    args = ["init", "--startup-command", "python app.py", "--yes", "--no-input", "--json"]
    client = Client()
    assert main(args, client) == 0
    first = (repo / ".audit-harness/project.json").read_bytes()
    assert main(args, client) == 0
    assert first == (repo / ".audit-harness/project.json").read_bytes()
    assert json.loads(capsys.readouterr().out.split("\n}\n")[0] + "\n}")["project"] == str(repo)
    assert discover(sub) == repo


def test_default_scope_is_full_and_full_still_requires_unknown_file_rule(repo, suite, capsys):
    config(repo, suite)
    client = Client()
    assert main(["run", "--repo", str(repo), "--yes", "--no-input", "--detach"], client) == 0
    assert client.payloads.pop()["source_scope"] == "full"
    (repo / "new.py").write_text("new = 2\n")
    assert main(["run", "--full", "--repo", str(repo), "--yes", "--no-input"], client) == 2
    assert client.payloads == []


def test_project_run_reuses_suite_without_document_or_model(repo, suite, capsys):
    config(repo, suite)
    client = Client()
    assert (
        main(
            ["run", "--full", "--repo", str(repo), "--yes", "--no-input", "--detach", "--json"],
            client,
        )
        == 0
    )
    value = client.payloads[0]
    assert validate_suite(value["acceptance_suite"]) == validate_suite(suite)
    assert "api_document_markdown" not in value
    assert value["expected_source_digest"]
    assert json.loads(capsys.readouterr().out)["delivery_verdict"] == "尚未执行"


def test_freeze_worktree_combines_index_changes_and_unknown_files_without_touching_index(
    repo, suite, tmp_path
):
    (repo / "app.py").write_text("value = 2\n")
    git(repo, "add", "app.py")
    original_index = (repo / ".git/index").read_bytes()
    (repo / "app.py").write_text("value = 3\n")
    (repo / "new.py").write_text("new = 4\n")
    req = request(repo, suite, "worktree", include_untracked=True)
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    store = SnapshotStore(settings)
    manifest = store.freeze(req)
    frozen = store.source(req.input_snapshot)
    assert (frozen / "app.py").read_text() == "value = 3\n"
    assert (frozen / "new.py").read_text() == "new = 4\n"
    assert "+value = 3" in req.patch and "new.py" in req.patch
    assert (repo / ".git/index").read_bytes() == original_index
    (repo / "app.py").write_text("value = 100\n")
    assert (frozen / "app.py").read_text() == "value = 3\n"
    assert manifest["head"] == git(repo, "rev-parse", "HEAD")


def test_branch_uses_merge_base_and_excludes_dirty_business_code(repo, suite, tmp_path):
    git(repo, "checkout", "-b", "feature")
    (repo / "app.py").write_text("value = 2\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "feature")
    (repo / "app.py").write_text("value = 99\n")
    with pytest.raises(ValueError, match="未提交"):
        plan(repo, scope="branch", branch="main")
    req = request(repo, suite, "branch", comparison_branch="main", allow_dirty=True)
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    store.freeze(req)
    assert (store.source(req.input_snapshot) / "app.py").read_text() == "value = 2\n"
    assert req.base_commit == git(repo, "rev-parse", "main")
    assert "+value = 2" in req.patch and "99" not in req.patch


def _commit(repo, message):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("start_at_head", [False, True])
def test_commit_range_includes_start_and_freezes_only_committed_code(
    repo, suite, tmp_path, start_at_head
):
    a = git(repo, "rev-parse", "HEAD")
    (repo / "b.py").write_text("b = 2\n")
    b = _commit(repo, "B")
    (repo / "app.py").write_text("value = 3\n")
    c = _commit(repo, "C")
    (repo / "d.py").write_text("d = 4\n")
    d = _commit(repo, "D")
    (repo / "app.py").write_text("value = 999\n")
    git(repo, "add", "app.py")
    (repo / "new.py").write_text("UNCOMMITTED\n")
    (repo / "d.py").unlink()
    index = (repo / ".git/index").read_bytes()
    start = d if start_at_head else b[:10]
    req = request(repo, suite, "commit", comparison_commit=start)
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    manifest = store.freeze(req)
    frozen = store.source(req.input_snapshot)
    assert req.base_commit == (c if start_at_head else a)
    assert manifest["start_commit"] == (d if start_at_head else b)
    assert manifest["changed_paths"] == (["d.py"] if start_at_head else ["app.py", "b.py", "d.py"])
    assert "d.py" in req.patch
    assert ("b.py" in req.patch) is not start_at_head
    assert "999" not in req.patch and "new.py" not in req.patch
    assert (frozen / "app.py").read_text() == "value = 3\n"
    assert (frozen / "d.py").is_file()
    assert not (frozen / "new.py").exists()
    assert (repo / ".git/index").read_bytes() == index


def test_commit_range_root_commit_and_final_net_difference(repo, suite, tmp_path):
    root = git(repo, "rev-parse", "HEAD")
    req = request(repo, suite, "commit", comparison_commit=root)
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    store.freeze(req)
    assert "new file mode" in req.patch and "+value = 1" in req.patch
    (repo / "app.py").write_text("value = 2\n")
    b = _commit(repo, "B")
    (repo / "app.py").write_text("value = 1\n")
    _commit(repo, "revert B")
    assert plan(repo, scope="commit", commit=b)[0]["changed_paths"] == []


def test_commit_range_rejects_unrelated_and_invalid_start(repo):
    root = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-b", "other")
    (repo / "app.py").write_text("other = 1\n")
    unrelated = _commit(repo, "other")
    git(repo, "checkout", "main")
    assert git(repo, "rev-parse", "HEAD") == root
    with pytest.raises(ValueError, match="历史"):
        plan(repo, scope="commit", commit=unrelated)
    with pytest.raises(ValueError, match="Git 操作失败"):
        plan(repo, scope="commit", commit="deadbeef")


def test_commit_range_merge_uses_first_parent(repo, suite, tmp_path):
    root = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-b", "feature")
    (repo / "feature.py").write_text("feature = 1\n")
    _commit(repo, "feature")
    git(repo, "checkout", "main")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@local",
        "merge",
        "--no-ff",
        "feature",
        "-m",
        "merge",
    )
    req = request(repo, suite, "commit", comparison_commit="HEAD")
    SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")).freeze(req)
    assert req.base_commit == root
    assert "feature.py" in req.patch


@pytest.mark.parametrize("scope_args", [["--worktree"], ["--base", "HEAD"]])
def test_incremental_cli_submits_resolvable_frozen_scope(repo, suite, scope_args):
    config(repo, suite)
    (repo / "new.py").write_text("new = 2\n")
    (repo / ".gitignore").write_text("ignored.py\n")
    (repo / "ignored.py").write_text("IGNORED\n")
    client = Client()
    assert (
        main(
            ["run", *scope_args, "--repo", str(repo), "--yes", "--no-input", "--detach", "--json"],
            client,
        )
        == 0
    )
    payload = client.payloads[0]
    assert payload["audit_mode"] == "change"
    manifest, files = plan(
        repo,
        scope=payload["source_scope"],
        commit=payload["comparison_commit"],
        include_untracked=payload["include_untracked"],
        config_path=payload["project_config"],
    )
    assert manifest["digest"] == payload["expected_source_digest"]
    if scope_args == ["--worktree"]:
        assert payload["include_untracked"] is True
        assert "new.py" in files
        assert "ignored.py" not in files
    else:
        assert payload["comparison_commit"] == git(repo, "rev-parse", "HEAD")
        assert "new.py" not in files
    AuditCreateRequest.model_validate(payload)


@pytest.mark.parametrize(
    "flags", [["--worktree"], ["--worktree", "--exclude-untracked"], ["--base", "HEAD"]]
)
def test_incremental_no_changes_exits_before_services(repo, suite, flags, monkeypatch, capsys):
    config(repo, suite)
    if "--base" in flags:
        (repo / "empty.txt").touch()
        _commit(repo, "add empty")
        git(
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@local",
            "commit",
            "--allow-empty",
            "-m",
            "empty change",
        )
    elif "--exclude-untracked" in flags:
        (repo / "new.py").write_text("new = 1\n")

    def forbidden(*args):
        pytest.fail("No-change runs must not start services")

    monkeypatch.setattr("app.cli.service_manager.ensure_client", forbidden)
    client = Client()
    assert main(["run", *flags, "--repo", str(repo), "--no-input", "--json"], client) == 0
    assert json.loads(capsys.readouterr().out)["audit_id"] is None
    assert client.payloads == []


@pytest.mark.parametrize(
    "flags",
    [
        ["--worktree", "--base", "HEAD"],
        ["--full", "--base", "HEAD"],
        ["--base", "HEAD", "--include-untracked"],
        ["--base", "deadbeef"],
    ],
)
def test_invalid_incremental_options_do_not_submit(repo, suite, flags):
    config(repo, suite)
    client = Client()
    assert main(["run", *flags, "--repo", str(repo), "--no-input"], client) == 2
    assert client.payloads == []


@pytest.mark.parametrize("scope", ["commit", "worktree"])
async def test_incremental_cli_to_queue_and_worker_workspace(repo, suite, tmp_path, scope):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db.base import Base
    from app.dependencies import build_audit_service
    from app.services.project_service import ProjectService
    from app.services.workspace_service import WorkspaceService

    config(repo, suite)
    (repo / "app.py").write_text("value = 2\n")
    if scope == "commit":
        _commit(repo, "change")
        (repo / "app.py").write_text("DIRTY_NOT_AUDITED\n")
    client = Client()
    flags = ["--base", "HEAD"] if scope == "commit" else ["--worktree"]
    assert (
        main(["run", *flags, "--repo", str(repo), "--yes", "--no-input", "--detach"], client) == 0
    )
    settings = Settings(
        _env_file=None,
        audit_repo_root=repo.parent,
        workspace_root=tmp_path / "data/jobs",
        local_access_root=tmp_path / "access",
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'incremental.db'}")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            project = await ProjectService(db, settings).register(name="repo", repo=str(repo))
            payload = {**client.payloads[0], "project_id": project.project_id}
            req = AuditCreateRequest.model_validate(payload)
            job = await build_audit_service(db, settings).create(req)
            assert job.status == "queued" and job.request_json["source_scope"] == scope
            assert "+value = 2" in job.request_json["patch"]
            (repo / "app.py").write_text("MODIFIED_AFTER_QUEUE\n")
            workspace, _ = await WorkspaceService(settings).prepare(
                audit_id=job.id,
                repo=str(repo),
                audit_mode="change",
                base_commit=req.base_commit,
                patch=req.patch,
                snapshot_ref=req.input_snapshot,
            )
            assert (workspace / "app.py").read_text() == "value = 2\n"
    finally:
        await engine.dispose()


def test_commit_material_analysis_uses_head_not_dirty_files(repo):
    from app.services.project_analysis_service import project_materials

    (repo / "app.py").write_text("DIRTY_NOT_AUDITED\n")
    (repo / "new.py").write_text("UNTRACKED_NOT_AUDITED\n")
    material = project_materials(repo, scope="commit", purpose="acceptance")
    assert "value = 1" in json.dumps(material)
    assert "NOT_AUDITED" not in json.dumps(material)


def test_snapshot_rejects_source_drift_and_invalid_input(repo, suite, tmp_path):
    before, _ = plan(repo)
    req = request(repo, suite, expected_source_digest=before["digest"])
    (repo / "app.py").write_text("different\n")
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    with pytest.raises(ValueError, match="变化"):
        store.freeze(req)
    (repo / "binary.dat").write_bytes(b"a\0b")
    with pytest.raises(ValueError, match="二进制"):
        plan(repo, include_untracked=True)
    with pytest.raises(ValueError):
        store.source("../../escape")


def test_gitignored_audit_material_is_frozen(repo, suite, tmp_path):
    config(repo, suite)
    (repo / ".gitignore").write_text(".audit-harness/\n")
    req = request(repo, suite)
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    store.freeze(req)
    assert (store.source(req.input_snapshot) / ".audit-harness/project.json").is_file()


@pytest.mark.parametrize(
    "change", ["empty", "duplicate", "dependency", "cycle", "variable", "absolute"]
)
def test_supplied_and_generated_suites_share_semantic_rejection(suite, change):
    import copy

    value = copy.deepcopy(suite)
    test = value["tests"][0]
    if change == "empty":
        value["tests"] = []
    if change == "duplicate":
        value["tests"].append(dict(test))
    if change == "dependency":
        test["depends_on"] = ["missing"]
    if change == "cycle":
        test["depends_on"] = ["health"]
    if change == "variable":
        test["path"] = "/items/{{unknown}}"
    if change == "absolute":
        test["path"] = "http://outside/health"
    with pytest.raises(ValueError):
        validate_suite(value)


async def test_generation_cache_and_explicit_regeneration(repo, tmp_path):
    (repo / "API.md").write_text("GET /health returns 200 with status ok.")

    class Provider:
        calls = 0

        async def generate_json(self, **kwargs):
            self.calls += 1
            return {
                "endpoints": [
                    {
                        "name": "health",
                        "method": "GET",
                        "path": "/health",
                        "expected_status": 200,
                        "expected_json": {"status": "ok"},
                    }
                ]
            }

    settings = Settings(_env_file=None, test_suite_cache_root=tmp_path / "cache")
    provider = Provider()
    service = PreparationService(settings, provider)
    a = await service.generate(repo, document="API.md")
    b = await service.generate(repo, document="API.md")
    c = await service.generate(repo, document="API.md", regenerate=True)
    assert provider.calls == 2
    assert a["suite"] == b["suite"]
    assert a["metadata"]["source"] == "llm_generated" and b["metadata"]["source"] == "llm_cache"
    assert c["metadata"]["source"] == "llm_generated"
    assert not (repo / ".audit-harness").exists()


@pytest.mark.parametrize(
    "state,gate,code",
    [
        ("passed", "pass", 0),
        ("passed", "fail", 1),
        ("passed", "inconclusive", 5),
        ("error", None, 3),
        ("cancelled", None, 6),
        ("timed_out", None, 6),
    ],
)
def test_run_exit_codes_distinguish_execution_and_delivery(state, gate, code):
    assert conclusion_code({"status": state, "quality": {"gate": {"status": gate}}}) == code


def test_check_does_not_connect_or_start_environment(repo, suite, capsys):
    config(repo, suite)
    assert main(["check", "--repo", str(repo), "--json"], Client()) == 0
    assert json.loads(capsys.readouterr().out)["environment_started"] is False


async def test_service_config_priority_and_prequeue_snapshot(repo, suite, tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db.base import Base
    from app.dependencies import build_audit_service
    from app.schemas.environment import EnvironmentInput
    from app.services.project_service import ProjectService
    from app.services.workspace_service import WorkspaceService

    config(repo, suite)
    settings = Settings(
        _env_file=None,
        audit_repo_root=repo.parent,
        workspace_root=tmp_path / "data/jobs",
        local_access_root=tmp_path / "access",
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'audit.db'}")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            projects = ProjectService(db, settings)
            project = await projects.register(name="repo", repo=str(repo))
            assert (
                await projects.register(name="repo", repo=str(repo))
            ).project_id == project.project_id
            await projects.set_environment(
                project.project_id,
                EnvironmentInput(
                    mode="existing", base_url="http://127.0.0.1:9876", readiness={"path": "/health"}
                ),
            )
            service = build_audit_service(db, settings)
            req = AuditCreateRequest(
                repo=str(repo),
                project_id=project.project_id,
                requester_id="test",
                audit_mode="full",
                source_scope="full",
                llm_policy="disabled",
            )
            job = await service.create(req)
            assert req.environment.mode == "temporary"
            assert req.environment_source == "repository"
            assert req.api_document_markdown is None
            assert job.status == "queued" and job.request_json["acceptance_suite"]
            (repo / "app.py").write_text("changed after queue\n")
            workspace, _ = await WorkspaceService(settings).prepare(
                audit_id=job.id,
                repo=str(repo),
                audit_mode="full",
                base_commit=None,
                patch=None,
                snapshot_ref=req.input_snapshot,
            )
            assert (workspace / "app.py").read_text() == "value = 1\n"
            override = AuditCreateRequest(
                repo=str(repo),
                project_id=project.project_id,
                requester_id="test",
                audit_mode="full",
                source_scope="full",
                llm_policy="disabled",
                environment=EnvironmentInput(
                    mode="existing", base_url="http://127.0.0.1:9877", readiness={}
                ),
            )
            await service.create(override)
            assert override.environment_source == "request"
            assert override.environment.base_url.endswith("9877")
            from app.core.exceptions import InvalidInputError

            count_before = len(list((tmp_path / "data/inputs").iterdir()))

            def reject_image(*args):
                raise InvalidInputError("unsupported image")

            monkeypatch.setattr(service.image_policy, "for_profile", reject_image)
            rejected = AuditCreateRequest(
                repo=str(repo),
                project_id=project.project_id,
                requester_id="test",
                audit_mode="full",
                source_scope="full",
                llm_policy="disabled",
            )
            with pytest.raises(InvalidInputError, match="unsupported image"):
                await service.create(rejected)
            assert len(list((tmp_path / "data/inputs").iterdir())) == count_before
    finally:
        await engine.dispose()


def test_delete_rename_and_empty_change_handled_without_mutating_repo(repo, suite, tmp_path):
    (repo / "old.py").write_text("old_name = 1\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "add")
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    store = SnapshotStore(settings)
    empty = request(repo, suite, "worktree", include_untracked=True)
    with pytest.raises(ValueError, match="没有可审计"):
        store.freeze(empty)
    (repo / "app.py").unlink()
    (repo / "old.py").rename(repo / "renamed.py")
    req = request(repo, suite, "worktree", include_untracked=True)
    store.freeze(req)
    assert "deleted file mode" in req.patch and "rename from old.py" in req.patch
    assert not (store.source(req.input_snapshot) / "app.py").exists()
    assert (store.source(req.input_snapshot) / "renamed.py").read_text() == "old_name = 1\n"


def test_generation_failure_and_cancel_preserve_original_files(repo, suite, monkeypatch):
    config(repo, suite)
    old = (repo / ".audit-harness/tests/api-acceptance.json").read_bytes()

    class Failing(Client):
        def prepare_project(self, *args):
            raise ValueError("模拟生成失败")

    assert (
        main(
            [
                "init",
                "--repo",
                str(repo),
                "--regenerate",
                "--document",
                "API.md",
                "--yes",
                "--no-input",
            ],
            Failing(),
        )
        == 2
    )
    assert (repo / ".audit-harness/tests/api-acceptance.json").read_bytes() == old
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "2")
    assert main(["init", "--repo", str(repo)], Client()) == 2
    assert (repo / ".audit-harness/tests/api-acceptance.json").read_bytes() == old


async def test_generation_rejects_credential_material_before_model_call(repo, tmp_path):
    class Provider:
        async def generate_json(self, **kwargs):
            raise AssertionError("must not call model")

    (repo / ".env").write_text("TOKEN=not-a-contract\n")
    service = PreparationService(Settings(_env_file=None), Provider())
    with pytest.raises(ValueError, match="Markdown"):
        await service.generate(repo, document=".env")


def test_branch_binary_change_is_explicitly_rejected(repo):
    (repo / "data.bin").write_bytes(b"\0binary")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "binary")
    with pytest.raises(ValueError, match="二进制"):
        plan(repo, scope="branch", branch="HEAD~1")


def test_shared_code_snapshot_handles_tracked_worktree_diff(repo, suite, tmp_path):
    from app.environments.execution import code_snapshot

    (repo / "app.py").write_text("value = 2\n")
    req = request(repo, suite, "worktree")
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    store.freeze(req)
    observed = code_snapshot(store.source(req.input_snapshot))
    assert observed["dirty"] and observed["difference_digest"]


async def test_existing_environment_connection_check_is_read_only(repo, suite, monkeypatch):
    from types import SimpleNamespace

    import httpx

    import app.api.v1.routes.projects as routes
    from app.api.v1.routes.projects import PreparationRequest, check_project_connection

    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/health"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)
    before = (repo / ".audit-harness/project.json").read_bytes()

    class Projects:
        def __init__(self, *args):
            pass

        async def get(self, *args):
            return SimpleNamespace(last_path=str(repo))

        async def verify_checkout(self, *args):
            pass

    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setattr(routes, "ProjectService", Projects)
    monkeypatch.setattr(
        "app.environments.security.TargetTransport", lambda *a, **kw: httpx.MockTransport(handler)
    )
    result = await check_project_connection(
        "project", PreparationRequest(), None, Settings(_env_file=None)
    )
    assert result.data["status"] == "passed" and result.data["deployment_verified"] is False
    assert calls == ["GET"] and (repo / ".audit-harness/project.json").read_bytes() == before


def test_service_stop_does_not_signal_reused_pid(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.cli.service_manager import ServiceManager

    manager = ServiceManager(SimpleNamespace(server="http://127.0.0.1:5555"))
    manager.root = tmp_path / "managed"
    monkeypatch.setattr(
        manager, "_read", lambda: {"processes": {"api": {"pid": 123, "identity": "old"}}}
    )
    monkeypatch.setattr("app.cli.service_manager.identity", lambda pid: "different process")

    def forbidden(*args):
        raise AssertionError("must not signal another process")

    monkeypatch.setattr("app.cli.service_manager.os.kill", forbidden)
    assert manager.operate("stop")["stopped"]


def test_project_environment_default_is_reused_without_questions(repo, suite, capsys):
    atomic_json(repo, ".audit-harness/project.json", {"version": 1})
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)

    class Defaults(Client):
        def project_environment(self, project):
            return {
                "environment": {
                    "mode": "existing",
                    "base_url": "http://127.0.0.1:9999",
                    "readiness": {"path": "/health"},
                }
            }

    assert main(["init", "--repo", str(repo), "--yes", "--no-input", "--json"], Defaults()) == 0
    assert load_config(repo).environment.mode == "existing"
    assert json.loads(capsys.readouterr().out)["environment"]["base_url"].endswith("9999")


def test_manual_interaction_has_two_choices_and_one_missing_input(repo, suite, monkeypatch, capsys):
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1", "python app.py", "1"])
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    assert main(["init", "--repo", str(repo), "--manual-config"], Client()) == 0
    assert len(prompts) == 3
    assert load_config(repo).startup.command == "python app.py"


@pytest.mark.parametrize("unsafe", [False, True])
async def test_compose_generation_is_only_a_policy_checked_candidate(repo, unsafe):
    (repo / "environment.md").write_text(
        "Use the approved Python image. Serve port 8000; GET /health is ready.\n"
    )
    content = {
        "services": {
            "api": {"image": "audit-harness/python-basic:3.11", "command": ["python", "app.py"]}
        }
    }
    if unsafe:
        content["services"]["api"]["privileged"] = True

    class Provider:
        async def generate_json(self, **kwargs):
            return {
                "version": 1,
                "environment": {
                    "mode": "temporary",
                    "provider": "compose",
                    "readiness": {"path": "/health"},
                    "compose": {"content": content, "target_service": "api", "port": 8000},
                },
            }

    service = PreparationService(Settings(_env_file=None), Provider())
    if unsafe:
        with pytest.raises(ValueError):
            await service.generate(repo, document="environment.md", kind="compose")
    else:
        result = await service.generate(repo, document="environment.md", kind="compose")
        assert result["requires_confirmation"] and result["environment"]["provider"] == "compose"
    assert not (repo / ".audit-harness/compose.yaml").exists()


async def test_generation_with_missing_contract_fields_does_not_become_ready(repo, tmp_path):
    (repo / "API.md").write_text("GET /health; response requirement is not specified.\n")

    class Provider:
        async def generate_json(self, **kwargs):
            return {
                "endpoints": [{"name": "health", "method": "GET", "path": "/health"}],
                "missing_fields": ["成功响应要求缺失"],
            }

    service = PreparationService(
        Settings(_env_file=None, test_suite_cache_root=tmp_path / "cache"), Provider()
    )
    with pytest.raises(ValueError, match="缺项"):
        await service.generate(repo, document="API.md")
    assert not (repo / ".audit-harness").exists()


def test_terminal_explains_a_first_audit_without_treating_missing_baseline_as_failure():
    from app.cli.project_commands import _result_summary
    from app.services.quality_service import QualityService
    from tests.test_recovery_facts import report

    data = report()
    data["code_review"]["comparison"]["baseline_audit_id"] = None
    from app.services.project_service import DEFAULT_POLICY

    data["project_policy"] = {**DEFAULT_POLICY, "policy_id": "current", "version": 2}
    data["quality"] = QualityService().build(data)
    assert data["quality"]["gate"]["status"] == "pass"
    assert data["quality"]["gate"]["history"]["status"] == "not_performed"
    assert "缺少可比较的审计基线" not in _result_summary(data)


@pytest.mark.parametrize(
    "changed,owned,idle",
    [
        (False, True, True),
        (True, False, True),
        (True, True, False),
        (True, True, True),
    ],
)
def test_managed_source_refresh(tmp_path, monkeypatch, changed, owned, idle):
    from types import SimpleNamespace

    from app.cli.service_manager import ServiceManager

    manager = ServiceManager(SimpleNamespace(server="http://127.0.0.1:5555"))
    manager.root = tmp_path / "managed"
    data = {
        "processes": {"api": {"owned": True}, "worker": {"owned": owned}},
        "source_fingerprint": "original",
        "authorized_root": str(tmp_path),
    }
    monkeypatch.setattr(manager, "_read", lambda: data)
    monkeypatch.setattr(manager, "_alive", lambda row: row.get("owned"))
    monkeypatch.setattr(manager, "_idle", lambda: idle)
    monkeypatch.setattr(manager, "reachable", lambda: {"worker_active": True})
    monkeypatch.setattr(
        "app.cli.service_manager.source_fingerprint", lambda: "changed" if changed else "original"
    )
    stops = []

    def stop(data, *, order):
        stops.append(order)
        raise RuntimeError("restart reached")

    monkeypatch.setattr(manager, "_stop", stop)
    if changed and owned and idle:
        with pytest.raises(RuntimeError, match="restart reached"):
            manager.operate("start", refresh=True)
        assert stops == [("api", "worker")]
    else:
        assert manager.operate("start", refresh=True)["reused"]
        assert not stops
