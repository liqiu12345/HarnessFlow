"""FastAPI dependency wiring shared by API and independent task runners."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_testing.schema_validator import ApiSchemaValidator
from app.api_testing.test_suite_freezer import TestSuiteFreezer
from app.core.config import Settings, get_settings
from app.db.session import async_session_factory
from app.dependency_images.builder import DependencyImageManager
from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
from app.memory.test_suite_cache import LlmTestSuiteCache
from app.parsers.api_document_parser import LlmApiDocumentParser
from app.parsers.basic_log_parser import BasicLogParser
from app.planners.check_planner import ProfileCheckPlanner
from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider
from app.runners.command_policy import CommandPolicy
from app.runners.docker_runner import DockerSandboxRunner
from app.runners.image_policy import ImagePolicy
from app.services.api_test_service import ApiTestService
from app.services.audit_service import AuditService
from app.services.code_review_service import CodeReviewService
from app.services.report_service import ReportService
from app.services.workspace_service import WorkspaceService


async def get_session():
    """Provide one async SQLAlchemy session per request."""
    async with async_session_factory() as session:
        yield session


def build_audit_service(session: AsyncSession, settings: Settings) -> AuditService:
    """Assemble the production AuditService dependency graph."""
    command_policy = CommandPolicy()
    llm_provider = OpenAICompatibleLlmProvider(settings)
    api_test_service = ApiTestService(
        parser=LlmApiDocumentParser(llm_provider),
        validator=ApiSchemaValidator(),
        generator=SchemaAcceptanceTestGenerator(),
        freezer=TestSuiteFreezer(),
        cache=LlmTestSuiteCache(settings.test_suite_cache_root),
    )
    return AuditService(
        session=session,
        settings=settings,
        workspace_service=WorkspaceService(settings),
        dependency_image_manager=DependencyImageManager(settings),
        api_test_service=api_test_service,
        check_planner=ProfileCheckPlanner(command_policy),
        image_policy=ImagePolicy(settings),
        command_policy=command_policy,
        sandbox_runner=DockerSandboxRunner(settings),
        evidence_parser=BasicLogParser(),
        report_service=ReportService(),
        code_review_service=CodeReviewService(
            settings=settings,
            llm_provider=llm_provider,
        ),
    )


def get_audit_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuditService:
    """FastAPI dependency wrapper for AuditService."""
    return build_audit_service(session, settings)
