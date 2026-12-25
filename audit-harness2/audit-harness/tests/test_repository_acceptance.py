"""First-use acceptance without prewritten contracts; no live model calls."""

import copy
import json
import subprocess

import pytest

from app.cli.main import main
from app.core.config import Settings
from app.projects.onboarding import atomic_json, digest
from app.services.preparation_service import PreparationService
from app.services.repository_acceptance_service import BASELINE_WARNING


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "backend").mkdir(parents=True)
    (root / "backend/main.py").write_text(
        "from fastapi import FastAPI\napp=FastAPI()\n"
        '@app.get("/health")\ndef health(): return {"status":"ok"}\n'
    )
    for args in (
        ["init", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "initial"],
    ):
        subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)
    atomic_json(
        root,
        ".audit-harness/project.json",
        {
            "version": 1,
            "startup": {"command": "python backend/main.py", "port": 8000},
            "environment": {"mode": "temporary", "provider": "legacy"},
        },
    )
    return root


@pytest.fixture
def draft():
    return {
        "api_schema": {
            "endpoints": [
                {
                    "name": "健康检查",
                    "method": "GET",
                    "path": "/health",
                    "expected_status": 200,
                    "expected_json": {"status": "ok"},
                }
            ]
        },
        "evidence": {"GET /health": ["backend/main.py"]},
        "explanation": "从路由声明整理健康检查，其他业务尚未确认。",
    }


class Provider:
    def __init__(self, draft):
        self.draft, self.calls = draft, []

    async def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return copy.deepcopy(self.draft)


@pytest.mark.asyncio
async def test_project_draft_needs_no_document_and_reuses_validated_cache(repo, draft, tmp_path):
    provider = Provider(draft)
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    service = PreparationService(settings, provider)
    first = await service.generate(repo, kind="suite_from_project")
    assert first["metadata"]["basis"] == "implementation_draft"
    assert BASELINE_WARNING in first["suite"]["warnings"]
    assert "GET /health" in first["document_content"]
    assert first["metadata"]["document_digest"] == digest(first["document_content"])
    assert not (repo / ".audit-harness/tests").exists()
    second = await service.generate(repo, kind="suite_from_project")
    assert second["metadata"]["cache_hit"]
    assert first["suite"] == second["suite"]
    assert len(provider.calls) == 1
    await service.generate(repo, kind="suite_from_project", regenerate=True)
    assert len(provider.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["empty", "evidence", "origin"])
async def test_invalid_analysis_does_not_create_project_files(repo, draft, tmp_path, invalid):
    if invalid == "empty":
        draft["api_schema"]["endpoints"] = []
    elif invalid == "evidence":
        draft["evidence"]["GET /health"] = ["not-read.py"]
    else:
        draft["api_schema"]["endpoints"][0]["path"] = "//external.example/health"
        draft["evidence"] = {"GET //external.example/health": ["backend/main.py"]}
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    old = (repo / ".audit-harness/project.json").read_bytes()
    if invalid == "evidence":
        with pytest.raises(ValueError):
            await PreparationService(settings, Provider(draft)).generate(
                repo, kind="suite_from_project"
            )
    else:
        result = await PreparationService(settings, Provider(draft)).generate(
            repo, kind="suite_from_project"
        )
        assert result["status"] == "needs_input"
        assert result["suite"] is None
        assert result["record_path"]
    assert (repo / ".audit-harness/project.json").read_bytes() == old
    assert not (repo / ".audit-harness/tests").exists()
    assert not list((tmp_path / "data/acceptance-drafts").glob("*.compiled.json"))


@pytest.mark.asyncio
async def test_unavailable_interfaces_do_not_block_available_queries(repo, draft, tmp_path):
    draft["api_schema"]["missing_fields"] = ["生成接口需要外部模型", "订单详情没有数据来源"]
    draft["api_schema"]["endpoints"].append(
        {
            "name": "创建",
            "method": "POST",
            "path": "/items",
            "expected_status": 201,
        }
    )
    draft["evidence"]["POST /items"] = ["backend/main.py"]
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    result = await PreparationService(settings, Provider(draft)).generate(
        repo, kind="suite_from_project"
    )
    assert all(t["method"] == "GET" for t in result["suite"]["tests"])
    assert result["metadata"]["coverage"] == "basic_readonly"
    assert any("生成接口" in w for w in result["suite"]["warnings"])


@pytest.mark.asyncio
async def test_indirect_unread_citation_does_not_block_read_evidence(repo, draft, tmp_path):
    draft["evidence"]["GET /health"].append("backend/referenced-but-not-read.json")
    draft["api_schema"]["endpoints"].append(
        {
            "name": "无依据",
            "method": "GET",
            "path": "/unsupported",
            "expected_status": 200,
        }
    )
    draft["evidence"]["GET /unsupported"] = ["not-read.py"]
    result = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"), Provider(draft)
    ).generate(repo, kind="suite_from_project")
    assert [t["path"] for t in result["suite"]["tests"]] == ["/health"]
    assert result["evidence"] == {"GET /health": ["backend/main.py"]}
    assert any("间接引用未读取" in w for w in result["metadata"]["warnings"])
    assert any("没有实际读取" in w for w in result["metadata"]["warnings"])


@pytest.mark.asyncio
async def test_compiler_update_replays_complete_proposal_without_model(
    repo, draft, tmp_path, monkeypatch
):
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    provider = Provider(draft)
    service = PreparationService(settings, provider)
    first = await service.generate(repo, kind="suite_from_project")
    assert len(list((tmp_path / "data/acceptance-drafts").glob("*.proposal.json"))) == 1
    monkeypatch.setattr(
        "app.services.repository_acceptance_service.COMPILER_VERSION", "next-compiler"
    )
    second = await service.generate(repo, kind="suite_from_project")
    assert len(provider.calls) == 1
    assert second["metadata"]["analysis_cache_hit"]
    assert not second["metadata"]["cache_hit"]
    assert first["schema"] == second["schema"]


@pytest.mark.asyncio
async def test_malformed_branch_is_normalized_without_discarding_valid_result(
    repo, draft, tmp_path
):
    draft["api_schema"]["endpoints"].append({"path": "/broken"})
    draft["read_bindings"] = [{"target": "GET /broken"}]
    draft["evidence"]["GET /health"] = "./backend/main.py"
    result = await result_for(repo, draft, tmp_path)
    assert [test["path"] for test in result["suite"]["tests"]] == ["/health"]
    assert result["evidence"]["GET /health"] == ["backend/main.py"]
    assert any("无法解析" in warning for warning in result["suite"]["warnings"])


@pytest.mark.asyncio
async def test_branch_analysis_uses_committed_materials(repo, draft, tmp_path):
    (repo / "backend/main.py").write_text("UNCOMMITTED_DO_NOT_USE")
    provider = Provider(draft)
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    await PreparationService(settings, provider).generate(
        repo, kind="suite_from_project", scope="branch"
    )
    assert "UNCOMMITTED_DO_NOT_USE" not in provider.calls[0]["user_prompt"]
    assert "/health" in provider.calls[0]["user_prompt"]


class Client:
    def __init__(self, result, root):
        self.result, self.access_root, self.calls = result, root, []

    def register_project(self, repo):
        return {"project_id": "test"}

    def prepare_project(self, project_id, payload):
        self.calls.append(payload)
        return copy.deepcopy(self.result)


async def result_for(repo, draft, tmp_path):
    return await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"), Provider(draft)
    ).generate(repo, kind="suite_from_project")


@pytest.mark.asyncio
async def test_first_use_only_asks_choices_no_contract_path(
    repo, draft, tmp_path, monkeypatch, capsys
):
    client = Client(await result_for(repo, draft, tmp_path), tmp_path / "access")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers, prompts = iter(["1", "1"]), []

    def answer(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    assert main(["init", "--repo", str(repo)], client) == 0
    assert len(prompts) == 2
    output = capsys.readouterr().err
    for forbidden in ("候选", "没有有效套件", "缺少接口契约", "请指定仓库内 Markdown"):
        assert forbidden not in output
    assert "让 AI 从项目中整理测试建议" in output
    assert "GET /health" in output
    config = json.loads((repo / ".audit-harness/project.json").read_text())
    assert (repo / config["acceptance"]["document"]).is_file()
    assert (repo / config["acceptance"]["suite"]).is_file()
    assert client.calls[0]["kind"] == "suite_from_project"
    assert main(["init", "--repo", str(repo), "--yes", "--no-input"], client) == 0
    assert len(client.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["cancel", "drift"])
async def test_confirmation_cancel_or_source_drift_saves_nothing(
    repo, draft, tmp_path, monkeypatch, change
):
    client = Client(await result_for(repo, draft, tmp_path), tmp_path / "access")
    before = (repo / ".audit-harness/project.json").read_bytes()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def answer(prompt):
        if change == "drift":
            (repo / "backend/main.py").write_text("changed during confirmation")
            return "1"
        return "2"

    monkeypatch.setattr("builtins.input", answer)
    assert main(["init", "--repo", str(repo), "--generate-from-project"], client) == 2
    assert (repo / ".audit-harness/project.json").read_bytes() == before
    assert not list((repo / ".audit-harness").glob("API.generated*.md"))
    assert not (repo / ".audit-harness/tests").exists()


@pytest.mark.asyncio
async def test_fresh_project_four_choices_and_no_file_path_questions(
    repo, draft, tmp_path, monkeypatch, capsys
):
    result = await result_for(repo, draft, tmp_path)
    saved_config = json.loads((repo / ".audit-harness/project.json").read_text())
    (repo / ".audit-harness/project.json").unlink()

    class FreshClient(Client):
        def prepare_project(self, project_id, payload):
            if payload["kind"] == "project":
                self.calls.append(payload)
                return {
                    "config": saved_config,
                    "backend_directory": "backend",
                    "evidence": ["backend/main.py"],
                    "explanation": "从后端入口识别运行方式。",
                    "missing": [],
                    "metadata": {},
                }
            return super().prepare_project(project_id, payload)

    client = FreshClient(result, tmp_path / "access")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers, prompts = iter(["1", "1", "1", "1"]), []

    def answer(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    assert main(["init", "--repo", str(repo)], client) == 0
    assert len(prompts) == 4
    output = capsys.readouterr().err
    assert "是否使用以上运行配置" in output
    assert "本次只保存配置和验收内容，不启动审计" in output
    assert all("请选择" in p for p in prompts)
    assert "候选" not in output and "缺少" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["suite", "document"])
async def test_unified_existing_material_choice_accepts_arbitrary_names(
    repo, draft, tmp_path, monkeypatch, capsys, kind
):
    result = await result_for(repo, draft, tmp_path)
    if kind == "suite":
        material = "custom-tests.json"
        atomic_json(repo, material, result["suite"])
    else:
        material = "http-contract-v3.markdown"
        (repo / material).write_text(result["document_content"])
    client = Client(result, tmp_path / "access")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["2", material, "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert main(["init", "--repo", str(repo)], client) == 0
    output = capsys.readouterr().err
    assert "使用已有验收材料" in output
    assert "3. 取消" in output
    assert "使用已有接口说明" not in output and "使用已有验收文件" not in output
    if kind == "suite":
        assert client.calls == []
    else:
        assert client.calls[0]["kind"] == "suite"
        assert client.calls[0]["document"] == material


@pytest.mark.asyncio
async def test_actual_model_relation_orientation_normalizes_before_compilation(
    repo, draft, tmp_path
):
    draft["evidence"] = {"backend/main.py": ["GET /health"], "unread.py": ["GET /health"]}
    result = await result_for(repo, draft, tmp_path)
    assert result["evidence"] == {"GET /health": ["backend/main.py"]}
    assert any("unread.py" in warning for warning in result["metadata"]["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", [True, False])
async def test_catalog_only_output_bypasses_cache_and_gets_one_repair(
    repo, draft, tmp_path, repair
):
    (repo / "backend/main.py").write_text(
        "from fastapi import FastAPI, APIRouter\n"
        "app = FastAPI()\nrouter = APIRouter()\n"
        '@router.get("/health")\ndef health(): return {"status": "ok"}\n'
        'app.include_router(router, prefix="/api")\n'
    )
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    draft["api_schema"]["endpoints"][0]["path"] = "/api/health"
    draft["evidence"] = {"GET /api/health": ["backend/main.py"]}
    incomplete = {
        "catalog": [
            {
                "method": "GET",
                "path": "/health",
                "status": "executable",
                "evidence": ["backend/main.py"],
            }
        ],
        "coverage_notes": ["未核实应用挂载前缀。"],
        "_read_files": ["backend/main.py"],
    }
    initial = PreparationService(settings, Provider(draft))
    await initial.generate(repo, kind="suite_from_project")
    root = tmp_path / "data/acceptance-drafts"
    next(root.glob("*.compiled.json")).unlink()
    proposal = next(root.glob("*.proposal.json"))
    proposal.write_text(json.dumps(incomplete))

    class ToolProvider:
        def __init__(self):
            self.calls = []

        async def discover(self, transcript, *, context, **kwargs):
            self.calls.append(copy.deepcopy(context))
            if not transcript:
                return {
                    "tool_calls": [
                        {
                            "id": "mount",
                            "name": "read_source",
                            "arguments": {"path": "backend/main.py"},
                        }
                    ]
                }
            return {
                "final": copy.deepcopy(
                    draft if repair and context.get("submission_feedback") else incomplete
                )
            }

    provider = ToolProvider()
    result = await PreparationService(settings, provider).generate(repo, kind="suite_from_project")
    assert len(provider.calls) == 3
    assert "api_schema.endpoints" in provider.calls[-1]["submission_feedback"]["issue"]
    assert not result["metadata"]["analysis_cache_hit"]
    if repair:
        assert [test["path"] for test in result["suite"]["tests"]] == ["/api/health"]
        assert "api_schema" in json.loads(proposal.read_text())
    else:
        assert result["status"] == "needs_input"
        assert result["suite"] is None
        assert result["catalog"][0]["status"] == "insufficient_contract"
        assert any("api_schema.endpoints" in step for step in result["next_steps"])
        assert len(list(root.glob("*.incomplete.json"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("has_contract", [True, False])
async def test_openapi_is_authoritative_for_operations(repo, draft, tmp_path, has_contract):
    paths = ["/health", "/api/health", "/api/private"]
    draft["api_schema"]["endpoints"] = [
        {"name": path, "method": "GET", "path": path} for path in paths
    ]
    draft["evidence"] = {f"GET {path}": ["backend/main.py"] for path in paths}
    if has_contract:
        (repo / "openapi.json").write_text(
            json.dumps(
                {
                    "openapi": "3.1.0",
                    "paths": {
                        "/api/health": {
                            "get": {
                                "responses": {
                                    "200": {
                                        "content": {
                                            "application/json": {"schema": {"type": "object"}}
                                        }
                                    }
                                }
                            }
                        },
                        "/api/private": {
                            "get": {
                                "security": [{"bearer": []}],
                                "responses": {
                                    "200": {
                                        "content": {
                                            "application/json": {"schema": {"type": "array"}}
                                        }
                                    }
                                },
                            }
                        },
                    },
                }
            )
        )

    class IndexedProvider:
        async def discover(self, transcript, *, context, **kwargs):
            assert context.get("openapi_operations") == (
                ["GET /api/health", "GET /api/private"] if has_contract else None
            )
            if not transcript:
                return {
                    "tool_calls": [
                        {
                            "name": "read_source",
                            "arguments": {"path": "backend/main.py"},
                        }
                    ]
                }
            return {"final": copy.deepcopy(draft)}

    result = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"), IndexedProvider()
    ).generate(repo, kind="suite_from_project")
    compiled = [test["path"] for test in result["suite"]["tests"]]
    assert compiled == (["/api/health"] if has_contract else paths)
    if has_contract:
        rows = {row["path"]: row["status"] for row in result["catalog"]}
        assert rows["/api/private"] == "needs_credentials"
        assert any("不在 OpenAPI 契约" in warning for warning in result["suite"]["warnings"])


@pytest.mark.asyncio
async def test_contract_baseline_runs_when_model_supplies_no_endpoints(repo, tmp_path):
    import httpx

    from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
    from app.schemas.acceptance_test import AcceptanceTestSuite
    from app.services.repository_acceptance_service import RepositoryAcceptanceService

    def get(schema, **extras):
        return {
            "get": {
                **extras,
                "responses": {"200": {"content": {"application/json": {"schema": schema}}}},
            }
        }

    contract = {
        "openapi": "3.1.0",
        "paths": {
            "/items": get({"type": "array"}),
            "/health": get({"$ref": "#/components/schemas/Health"}),
            "/items/{id}": get({"type": "object"}),
            "/private": get({"type": "object"}, security=[{"bearer": []}]),
        },
        "components": {
            "schemas": {
                "Health": {
                    "type": "object",
                    "required": ["ok"],
                    "properties": {"ok": {"type": "boolean"}},
                }
            },
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
        },
    }
    service = RepositoryAcceptanceService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"),
        Provider({"catalog": []}),
    )
    value = await service.generate(repo, openapi=json.dumps(contract))
    suite = AcceptanceTestSuite.model_validate(value["suite"])
    assert [test.path for test in suite.tests] == ["/health", "/items"]
    assert any(row["status"] == "needs_credentials" for row in value["catalog"])
    assert any(row["status"] == "needs_data" for row in value["catalog"])

    def respond(request):
        return httpx.Response(200, json=[] if request.url.path == "/items" else {"ok": True})

    result = await HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs, transport=httpx.MockTransport(respond)
        )
    ).run(suite, "http://fixture")
    assert result.passed == 2 and result.failed == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["sample", "empty", "unknown"])
async def test_openapi_ref_fields_drive_detail_from_preparation(repo, tmp_path, mode):
    import httpx

    from app.analysis.openapi_index import MATERIAL
    from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
    from app.schemas.acceptance_test import AcceptanceTestSuite

    contract = {
        "openapi": "3.1.0",
        "paths": {
            "/records": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Page"}
                                }
                            }
                        }
                    }
                }
            },
            "/records/{lookup}": {
                "get": {
                    "parameters": [
                        {
                            "name": "lookup",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ],
                    "responses": {
                        "200": {"content": {"application/json": {"schema": {"type": "object"}}}}
                    },
                }
            },
        },
        "components": {
            "schemas": {
                "Page": {
                    "type": "object",
                    "properties": {
                        "packet": {"type": "array", "items": {"$ref": "#/components/schemas/Row"}}
                    },
                },
                "Row": {"type": "object", "properties": {"external_handle": {"type": "string"}}},
            }
        },
    }

    class Model:
        async def discover(self, transcript, *, context, **kwargs):
            facts = context["openapi_binding_facts"]
            assert facts["GET /records"]["response_fields"] == {
                "packet[].external_handle": "string"
            }
            assert facts["GET /records/{lookup}"]["required_parameters"] == [
                ["path", "lookup", "string"]
            ]
            return {
                "final": {
                    "api_schema": {"endpoints": []},
                    "evidence": {},
                    "read_bindings": []
                    if mode == "unknown"
                    else [
                        {
                            "source": "GET /records",
                            "target": "GET /records/{lookup}",
                            "variable": "handle",
                            "json_path": "packet[].external_handle",
                            "value_type": "string",
                            "template": "/records/{{handle}}",
                            "response_evidence": [MATERIAL],
                        }
                    ],
                }
            }

    proposal = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), Model()
    ).generate(repo, kind="suite_from_project", openapi=json.dumps(contract))
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/records":
            return httpx.Response(
                200,
                json={"packet": [] if mode == "empty" else [{"external_handle": "runtime-value"}]},
            )
        assert request.url.path == "/records/runtime-value"
        return httpx.Response(200, json={})

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs, transport=httpx.MockTransport(respond)
        )
    )
    outcome = await runner.run(
        AcceptanceTestSuite.model_validate(proposal["suite"]), "http://fixture"
    )
    assert outcome.failed == 0
    if mode == "sample":
        assert outcome.passed == 2 and paths == ["/records", "/records/runtime-value"]
    elif mode == "empty":
        assert paths == ["/records"] and outcome.skipped == 1
        assert "没有可用样本" in outcome.tests[1].skip_reason
    else:
        assert paths == ["/records"] and outcome.total == 1
        assert any(row["status"] == "needs_data" for row in proposal["catalog"])


@pytest.mark.asyncio
async def test_sparse_openapi_preserves_source_backed_detail(repo, draft, tmp_path):
    import httpx

    from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
    from app.schemas.acceptance_test import AcceptanceTestSuite

    source = "GET /records"
    target = "GET /records/{id}"
    draft["api_schema"]["endpoints"] = [
        {
            "name": "detail",
            "method": "GET",
            "path": "/records/{id}",
            "assertions": [{"path": "label", "operator": "type", "expected": "string"}],
        }
    ]
    draft["evidence"] = {target: ["backend/main.py"]}
    draft["read_bindings"] = [
        {
            "source": source,
            "target": target,
            "variable": "record",
            "json_path": "[].id",
            "template": "/records/{{record}}",
            "response_evidence": ["audit-input/openapi.json"],
        }
    ]
    contract = {
        "openapi": "3.1.0",
        "paths": {
            "/records": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {"id": {"type": "string"}},
                                        },
                                    }
                                },
                            }
                        }
                    }
                }
            },
            "/records/{id}": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {"schema": {}},
                            }
                        }
                    }
                }
            },
        },
    }
    result = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), Provider(draft)
    ).generate(repo, kind="suite_from_project", openapi=json.dumps(contract))
    paths = []

    def respond(request):
        paths.append(request.url.path)
        payload = [{"id": "actual"}] if request.url.path == "/records" else {"label": "valid"}
        return httpx.Response(200, json=payload)

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs, transport=httpx.MockTransport(respond)
        )
    )
    outcome = await runner.run(
        AcceptanceTestSuite.model_validate(result["suite"]), "http://fixture"
    )
    assert outcome.passed == 2
    assert paths == ["/records", "/records/actual"]


@pytest.mark.asyncio
@pytest.mark.parametrize("has_contract", [False, True])
async def test_initial_source_group_supports_binding_without_auth_false_positive(
    repo, tmp_path, has_contract
):
    entry = repo / "backend/main.py"
    entry.write_text(
        "from fastapi import FastAPI, APIRouter\n"
        "app = FastAPI()\nrouter = APIRouter()\n"
        '@router.get("/records")\ndef listing(): return {"rows": [{"ref": "test"}]}\n'
        '@router.get("/records/{key}")\ndef detail(key): return {"ref": key}\n'
        'app.include_router(router, prefix="/api")\n'
    )
    source = "GET /api/records"
    target = "GET /api/records/{key}"

    class Model:
        async def discover(self, transcript, *, context, **kwargs):
            assert transcript == []
            seed = context["source_group"]["backend/main.py"]
            assert 'prefix="/api"' in seed and '"ref"' in seed
            assert bool(context.get("openapi_operations")) == has_contract
            return {
                "final": {
                    "api_schema": {
                        "endpoints": [
                            {"name": key, "method": "GET", "path": key[4:]}
                            for key in (source, target)
                        ]
                    },
                    "evidence": {key: ["backend/main.py"] for key in (source, target)},
                    "catalog": [
                        {
                            "method": "GET",
                            "path": "/api/records",
                            "status": "executable",
                            "authentication": "none（路由未声明依赖鉴权）",
                            "evidence": ["backend/main.py"],
                        }
                    ],
                    "read_bindings": [
                        {
                            "source": source,
                            "target": target,
                            "variable": "key",
                            "json_path": "rows[].ref",
                            "template": "/api/records/{{key}}",
                            "response_evidence": ["backend/main.py"],
                        }
                    ],
                }
            }

    operations = {
        "openapi": "3.1.0",
        "paths": {
            key[4:]: {
                "get": {
                    "responses": {
                        "200": {"content": {"application/json": {"schema": {"type": "object"}}}}
                    }
                }
            }
            for key in (source, target)
        },
    }
    value = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), Model()
    ).generate(
        repo, kind="suite_from_project", openapi=json.dumps(operations) if has_contract else None
    )
    tests = {test["path"]: test for test in value["suite"]["tests"]}
    assert tests[target[4:]]["depends_on"] == [tests[source[4:]]["id"]]


@pytest.mark.asyncio
async def test_catalog_only_on_last_turn_gets_tool_free_compilation(repo, draft, tmp_path):
    class Model:
        calls = 0

        async def discover(self, transcript, *, context, allow_tools, **kwargs):
            self.calls += 1
            if self.calls <= 3:
                assert allow_tools
                return {
                    "tool_calls": [
                        {
                            "name": "read_source",
                            "arguments": {"path": "backend/main.py"},
                        }
                    ]
                }
            assert not allow_tools
            if self.calls == 4:
                return {"final": {"catalog": [], "coverage_notes": ["已核实健康检查。"]}}
            assert self.calls == 5
            assert context["discovered"]["coverage_notes"] == ["已核实健康检查。"]
            return {"final": copy.deepcopy(draft)}

    model = Model()
    result = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), model
    ).generate(repo, kind="suite_from_project")
    assert model.calls == 5
    assert [test["path"] for test in result["suite"]["tests"]] == ["/health"]


@pytest.mark.asyncio
async def test_complete_single_pass_draft_does_not_enter_tool_loop(repo, draft, tmp_path):
    class Model(Provider):
        async def discover(self, *args, **kwargs):
            pytest.fail("complete single-pass draft must not trigger tool discovery")

    model = Model(draft)
    prepared = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), model
    ).generate(repo, kind="suite_from_project")
    assert len(model.calls) == 1
    context = json.loads(model.calls[0]["user_prompt"])
    assert "backend/main.py" in context["materials"]["files"]
    assert prepared["suite"]["tests"][0]["path"] == "/health"


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["service.java", "blueprint.py"])
async def test_cross_framework_material_and_valid_draft_binding_gap(repo, tmp_path, filename):
    (repo / filename).write_text(
        '@GetMapping("/records")\nList<Row> list() { return records; }\n'
        '@GetMapping("/records/{key}")\nRow detail(String key) { return lookup(key); }\n'
        if filename.endswith(".java")
        else 'bp = Blueprint("records", __name__)\n'
        '@bp.get("/records")\ndef listing(): return records\n'
        '@bp.get("/records/<key>")\ndef detail(key): return lookup(key)\n'
    )
    source, target = "GET /records", "GET /records/{key}"
    first = {
        "api_schema": {"endpoints": [{"method": "GET", "path": "/records", "name": "list"}]},
        "catalog": [
            {
                "method": "GET",
                "path": "/records/{key}",
                "status": "needs_data",
                "evidence": [filename],
            }
        ],
        "evidence": {source: [filename]},
    }

    class Model(Provider):
        async def discover(self, transcript, *, context, **kwargs):
            assert context["binding_gaps"] == [target]
            if not transcript:
                return {"tool_calls": [{"name": "read_source", "arguments": {"path": filename}}]}
            assert "/records" in transcript[-1]["tool_results"][0]["text"]
            return {
                "final": {
                    "api_schema": {
                        "endpoints": [{"method": "GET", "path": "/records/{key}", "name": "detail"}]
                    },
                    "evidence": {target: [filename]},
                    "read_bindings": [
                        {
                            "source": source,
                            "target": target,
                            "variable": "key",
                            "json_path": "[].id",
                            "template": "/records/{{key}}",
                            "response_evidence": [filename],
                        }
                    ],
                }
            }

    model = Model(first)
    value = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), model
    ).generate(repo, kind="suite_from_project")
    assert filename in json.loads(model.calls[0]["user_prompt"])["materials"]["files"]
    tests = value["suite"]["tests"]
    assert [test["path"] for test in tests] == ["/records", "/records/{key}"]
    assert tests[1]["depends_on"] == [tests[0]["id"]]


@pytest.mark.asyncio
async def test_basic_get_omission_triggers_supplement(repo, tmp_path, draft):
    draft["catalog"] = [
        {
            "method": "GET",
            "path": "/info",
            "status": "insufficient_contract",
            "evidence": ["backend/main.py"],
        }
    ]

    class Model(Provider):
        async def discover(self, transcript, *, context, **kwargs):
            assert context["binding_gaps"] == ["GET /info"]
            return {
                "final": {
                    "api_schema": {
                        "endpoints": [
                            {
                                "method": "GET",
                                "path": "/info",
                                "name": "info",
                                "required_paths": ["version"],
                            }
                        ]
                    },
                    "evidence": {"GET /info": ["backend/main.py"]},
                }
            }

    result = await PreparationService(
        Settings(_env_file=None, workspace_root=tmp_path / "state/jobs"), Model(draft)
    ).generate(repo, kind="suite_from_project")
    assert [test["path"] for test in result["suite"]["tests"]] == ["/health", "/info"]
    assert result["suite"]["tests"][1]["assertions"][0]["path"] == "version"
