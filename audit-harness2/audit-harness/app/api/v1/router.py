from fastapi import APIRouter

from app.api.v1.routes.audits import router as audits_router
from app.api.v1.routes.projects import router as projects_router

router = APIRouter(prefix="/api/v1")
router.include_router(audits_router)
router.include_router(projects_router)

