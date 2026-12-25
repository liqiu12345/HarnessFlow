"""Reusable, bounded candidate generation; never executes project code."""

import json
import tempfile
from pathlib import Path

from app.api_testing.schema_validator import ApiSchemaValidator
from app.api_testing.suite_validator import validate_suite
from app.api_testing.test_suite_freezer import TestSuiteFreezer
from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
from app.memory.test_suite_cache import GENERATOR_VERSION, PARSER_PROMPT_VERSION, LlmTestSuiteCache
from app.parsers.api_document_parser import LlmApiDocumentParser
from app.projects.onboarding import digest, load_config, read_text
from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider
from app.schemas.audit import ProjectConfigInput
from app.services.api_test_service import ApiTestService


class PreparationService:
    def __init__(self, settings, provider=None):
        self.settings = settings
        self.provider = provider or OpenAICompatibleLlmProvider(settings)

    async def generate(
        self,
        repo,
        *,
        document=None,
        regenerate=False,
        kind="suite",
        config_path=".audit-harness/project.json",
        scope="full",
        branch=None,
        allow_dirty=False,
        commit=None,
        include_untracked=False,
        environment=None,
        openapi=None,
    ):
        if kind == "suite_from_project":
            from app.services.repository_acceptance_service import RepositoryAcceptanceService

            config = load_config(repo, config_path)
            return await RepositoryAcceptanceService(self.settings, self.provider).generate(
                repo,
                scope=scope,
                regenerate=regenerate,
                environment=environment or (config.environment if config else None),
                openapi=openapi,
                openapi_file=config.acceptance.openapi_file
                if config and config.acceptance
                else None,
            )
        if kind == "project":
            from app.services.project_analysis_service import ProjectAnalysisService

            return await ProjectAnalysisService(self.settings, self.provider).generate(
                repo, regenerate=regenerate
            )
        if kind == "suite_review":
            return await self._review_existing_suite(
                repo,
                config_path=config_path,
                environment=environment,
                regenerate=regenerate,
                scope=scope,
                branch=branch,
                commit=commit,
                include_untracked=include_untracked,
                allow_dirty=allow_dirty,
            )
        config = load_config(repo, config_path)
        document = document or (
            config.acceptance.document if config and config.acceptance else None
        )
        if not document:
            candidates = [
                n
                for n in (".audit-harness/API.md", "API.md", "docs/API.md")
                if (repo / n).is_file()
            ]
            if len(candidates) != 1:
                raise ValueError("请指定一份接口 Markdown：--document 路径；不能推测业务验收要求")
            document = candidates[0]
        if Path(document).suffix.lower() not in {".md", ".markdown"}:
            raise ValueError("首版生成只接受明确的 Markdown 验收依据，不读取环境或凭证文件")
        # Branch input reads committed material unless it is an explicit audit
        # material. No uncommitted business contract silently changes the target.
        if scope in {"branch", "commit"} and ".audit-harness" not in Path(document).parts:
            from app.projects.onboarding import git

            markdown = git(repo, "show", f"HEAD:{document}", binary=True).decode()
        else:
            markdown = read_text(repo, document, self.settings.max_api_document_chars)
        if not markdown.strip() or len(markdown) > self.settings.max_api_document_chars:
            raise ValueError("验收依据为空或超过大小限制")
        metadata = {
            "document": document,
            "document_digest": digest(markdown),
            "model": self.settings.llm_model,
            "parser_version": PARSER_PROMPT_VERSION,
            "generator_version": GENERATOR_VERSION,
            "scope": scope,
        }
        if kind == "compose":
            # A separate explicitly requested operation, one bounded model call.
            value = await self.provider.generate_json(
                system_prompt=(
                    "Return one JSON ProjectConfigInput containing only version and "
                    "environment. Propose a temporary compose environment from the "
                    "provided declaration. Never invent credentials or execute commands. "
                    "environment requires mode=temporary, provider=compose, readiness, "
                    "compose with content,target_service,port. If insufficient, return "
                    '{"missing":["specific missing input"]}.'
                ),
                user_prompt=json.dumps(
                    {
                        "declaration": markdown,
                        "current_config": config.model_dump(mode="json") if config else {},
                    },
                    ensure_ascii=False,
                ),
            )
            if value.get("missing"):
                raise ValueError("环境依据不足，请补充服务、镜像、端口和就绪条件")
            proposal = ProjectConfigInput.model_validate(value)
            env = proposal.environment
            if not env or env.mode != "temporary" or env.provider != "compose":
                raise ValueError("模型未返回合法 Compose 临时环境")
            from app.environments.compose import ComposePolicy
            from app.environments.security import EnvironmentError

            try:
                ComposePolicy(self.settings, repo, "candidate").validate(env.compose.content)
            except EnvironmentError as exc:
                raise ValueError(str(exc)) from exc
            return {
                "environment": env.model_dump(mode="json"),
                "metadata": metadata,
                "requires_confirmation": True,
            }
        with tempfile.TemporaryDirectory(prefix="suite-prepare-") as temporary:
            service = ApiTestService(
                parser=LlmApiDocumentParser(self.provider),
                validator=ApiSchemaValidator(),
                generator=SchemaAcceptanceTestGenerator(),
                freezer=TestSuiteFreezer(),
                cache=LlmTestSuiteCache(self.settings.test_suite_cache_root),
            )
            schema, suite, _, _, suite_hash, source = await service.prepare(
                markdown=markdown,
                input_dir=Path(temporary),
                model=self.settings.llm_model,
                regenerate=regenerate,
            )
        if schema.missing_fields:
            raise ValueError(
                "验收依据仍有缺项，请补充后再生成：" + "; ".join(schema.missing_fields)[:500]
            )
        validate_suite(suite)
        if (
            len(json.dumps(suite.model_dump(mode="json"), ensure_ascii=False))
            > self.settings.max_api_document_chars
        ):
            raise ValueError("生成套件超过输出大小上限，请收敛验收材料")
        metadata.update(
            source,
            suite_digest=suite_hash,
            warnings=schema.warnings,
            coverage_notes=["根据显式接口契约生成；仅验证套件中的请求和断言。", *schema.warnings][
                :10
            ],
            uncertain_fields={
                e.method + " " + e.path: e.uncertain_fields
                for e in schema.endpoints
                if e.uncertain_fields
            },
        )
        return {
            "suite": suite.model_dump(mode="json"),
            "schema": schema.model_dump(mode="json"),
            "metadata": metadata,
            "requires_confirmation": True,
        }

    async def _review_existing_suite(self, repo, *, config_path, regenerate, environment, **scope):
        from app.analysis.controller import PROTOCOL
        from app.analysis.inputs import capture, sanitize_model_data
        from app.analysis.suite_review import review_suite
        from app.security.files import private_directory, read_private, write_private

        config = load_config(repo, config_path)
        reference = (
            config.acceptance.suite
            if config and config.acceptance
            else (".audit-harness/tests/api-acceptance.json")
        )
        suite = json.loads(read_text(repo, reference))
        validate_suite(suite)
        files, memory, context, frozen = capture(
            repo, self.settings, config_path=config_path, **scope
        )
        environment = environment or (config.environment if config else None)
        if environment:
            context["environment"] = {
                "mode": environment.mode,
                "provider": environment.provider,
                "data_access": environment.data.access,
                "model_usage": environment.model_usage,
            }
        metadata = {
            **frozen,
            "context_digest": digest(context),
            "environment_digest": digest(
                environment.model_dump(mode="json") if environment else None
            ),
            "model": self.settings.llm_model,
            "prompt_version": "suite-analysis-v2",
            "protocol": PROTOCOL,
            "suite_digest": digest(suite),
            "repo": str(repo.resolve()),
        }
        key = digest(metadata)
        path = private_directory(self.settings.workspace_root.parent / "suite-review") / (
            key + ".json"
        )
        if path.is_file() and not regenerate:
            result = json.loads(read_private(path))
            result["metadata"] = {**metadata, "cache_hit": True}
            return result
        result = await review_suite(
            repo,
            suite,
            self.provider,
            model_suite=sanitize_model_data(suite, self.settings),
            files=files,
            memory=memory,
            context=context,
            read_only=bool(environment and environment.data.access == "read_only"),
        )
        _, _, _, after = capture(repo, self.settings, config_path=config_path, **scope)
        if after != frozen:
            raise ValueError("分析期间输入已变化，请重新准备；未修改套件")
        result["metadata"] = {**metadata, "cache_hit": False}
        if result.get("status") == "completed":
            write_private(path, result)
        return result
