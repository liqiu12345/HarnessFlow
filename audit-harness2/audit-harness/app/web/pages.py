"""Serve only the packaged UI routes, never fall back over API errors."""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

router = APIRouter(include_in_schema=False)
STATIC = Path(__file__).parent / "static"


def shell():
    index = STATIC / "index.html"
    if not index.is_file():
        return HTMLResponse(
            "<meta charset=utf-8><title>工作台尚未构建</title>"
            "<h1>工作台尚未构建</h1><p>请安装包含前端资源的新版本；"
            "开发环境在 frontend 执行 npm ci 和 npm run build。</p>"
            "<p>已有 CLI 审计仍可使用。</p>",
            status_code=503,
        )
    return FileResponse(index)


@router.get("/ui")
@router.get("/ui/")
def task_list():
    return shell()


@router.get("/ui/audits/{audit_id}")
def task_detail(audit_id: str):
    return shell()


@router.get("/ui/assets/{name}")
def asset(name: str):
    root = (STATIC / "assets").resolve()
    path = root / name
    if path.is_symlink() or path.resolve().parent != root or not path.is_file():
        raise HTTPException(404, "resource not found")
    return FileResponse(path)
