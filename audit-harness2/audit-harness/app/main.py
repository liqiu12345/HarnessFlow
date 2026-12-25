import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1.router import router as v1_router
from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.core.exceptions import AuditHarnessError
from app.core.logging import (
    configure_logging,
    request_id_context,
    sanitize_for_log,
    shutdown_logging,
)
from app.db.session import init_db
from app.middleware.request_logging import RequestLoggingMiddleware
from app.security.access_http import LocalAccessMiddleware, connect_page
from app.security.access_http import router as access_router
from app.web.pages import router as workbench_router

logger = logging.getLogger("audit_harness.exception")
settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app.security.access import LocalAccess

    LocalAccess(settings.local_access_root).initialize()
    configure_logging(settings)
    await init_db()
    try:
        yield
    finally:
        shutdown_logging()


app = FastAPI(
    title="Audit Harness",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(RequestLoggingMiddleware, settings=settings)
app.include_router(v1_router)

app.include_router(workbench_router)

app.state.local_settings = settings
app.add_middleware(LocalAccessMiddleware, settings=settings)
app.include_router(access_router)
app.add_api_route("/local/connect", connect_page, methods=["GET"], include_in_schema=False)
app.add_api_route("/health", lambda: {"status": "ok"}, methods=["GET"], include_in_schema=False)


@app.exception_handler(AuditHarnessError)
async def audit_error_handler(
    request: Request,
    exc: AuditHarnessError,
) -> JSONResponse:
    if exc.http_status >= 500:
        _log_exception(request, exc, exc.context)
    else:
        logger.warning(
            "BUSINESS_ERROR | method=%s | url=%s | code=%s "
            "| error_type=%s | detail=%s | context=%s",
            request.method,
            request.url.path,
            exc.code,
            type(exc).__name__,
            str(exc),
            sanitize_for_log(exc.context, settings.log_body_max_chars),
        )
    return JSONResponse(
        status_code=exc.http_status,
        content={
            "code": exc.code,
            "msg": exc.public_message,
            "data": None,
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    safe_errors = [
        {
            "loc": list(error.get("loc", [])),
            "msg": error.get("msg", "invalid value"),
            "type": error.get("type", "validation_error"),
        }
        for error in exc.errors()
    ]
    logger.warning(
        "REQUEST_VALIDATION_ERROR | method=%s | url=%s | errors=%s",
        request.method,
        request.url.path,
        sanitize_for_log(safe_errors, settings.log_body_max_chars),
    )
    error = ErrorCode.REQUEST_VALIDATION_ERROR
    return JSONResponse(
        status_code=error.http_status,
        content={
            "code": error.code,
            "msg": error.message,
            "data": {"errors": safe_errors},
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    error = {
        401: ErrorCode.UNAUTHORIZED,
        403: ErrorCode.FORBIDDEN,
        404: ErrorCode.RESOURCE_NOT_FOUND,
        405: ErrorCode.METHOD_NOT_ALLOWED,
        413: ErrorCode.REQUEST_TOO_LARGE,
        429: ErrorCode.API_RATE_LIMIT,
    }.get(exc.status_code, ErrorCode.API_REQUEST_ERROR)
    logger.warning(
        "HTTP_ERROR | method=%s | url=%s | status=%s | detail=%s",
        request.method,
        request.url.path,
        exc.status_code,
        sanitize_for_log(exc.detail, settings.log_body_max_chars),
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": error.code, "msg": error.message, "data": None},
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    _log_exception(request, exc)
    error = ErrorCode.SERVER_ERROR
    return JSONResponse(
        status_code=error.http_status,
        content={"code": error.code, "msg": error.message, "data": None},
    )


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(
    request: Request,
    exc: SQLAlchemyError,
) -> JSONResponse:
    _log_exception(request, exc)
    error = ErrorCode.DB_ERROR
    return JSONResponse(
        status_code=error.http_status,
        content={"code": error.code, "msg": error.message, "data": None},
    )


def _log_exception(
    request: Request,
    exc: Exception,
    context: dict | None = None,
) -> None:
    logger.error(
        "SYSTEM_ERROR | method=%s | url=%s | error_type=%s "
        "| detail=%s | context=%s | request_id=%s",
        request.method,
        request.url.path,
        type(exc).__name__,
        str(exc),
        sanitize_for_log(context or {}, settings.log_body_max_chars),
        request_id_context.get(),
        exc_info=(type(exc), exc, exc.__traceback__),
    )
