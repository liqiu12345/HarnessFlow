"""
LLM 运行时配置 API。

提供商列表、当前配置（脱敏）、动态更新 Key/模型（写入内存中的 settings，不写回 .env）。
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional, List
from core.config import settings
from core.settings_tree import runtime_config_tree
from api.deps import get_current_user


router = APIRouter(prefix="/api/config", tags=["config"])


class UpdateConfigRequest(BaseModel):
    """可更新字段均为可选；只提交需要改的项。"""
    anthropic_api_key: Optional[str] = None
    anthropic_base_url: Optional[str] = None
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None
    default_llm_provider: Optional[str] = None
    default_llm_model: Optional[str] = None


@router.get("/llm-providers")
async def get_llm_providers():
    """获取支持的大模型提供商列表（前端下拉框数据源）。"""
    return {
        "providers": [
            {
                "id": "anthropic",
                "name": "Anthropic (Claude)",
                "models": [
                    "MiniMax-M2.5",
                    "claude-opus-4-6",
                    "claude-sonnet-4-6",
                    "claude-3-5-sonnet-20241022",
                    "claude-haiku-4-5-20251001",
                ],
            },
            {
                "id": "openai",
                "name": "OpenAI 兼容（OpenAI / DeepSeek 等）",
                "models": [
                    "gpt-4o",
                    "gpt-4o-mini",
                    "gpt-4-turbo",
                    "deepseek-flash",
                    "deepseek-chat",
                    "deepseek-reasoner",
                    "deepseek-v4-pro",
                ],
            },
        ]
    }


@router.get("/current")
async def get_current_config():
    """获取当前配置（不返回 API KEY，只返回是否已配置）。"""
    return {
        "default_llm_provider": settings.default_llm_provider,
        "default_llm_model": settings.default_llm_model,
        "anthropic_base_url": settings.anthropic_base_url,
        "openai_base_url": settings.openai_base_url,
        "llm_provider_mode": settings.llm_provider_mode,
        "has_anthropic_key": bool(
            settings.anthropic_api_key
            and settings.anthropic_api_key != "your_anthropic_api_key_here"
        ),
        "has_openai_key": bool(
            settings.openai_api_key
            and settings.openai_api_key != "your_openai_api_key_here"
        ),
    }


@router.get("/runtime")
async def get_runtime_config_tree(user=Depends(get_current_user)):
    """集中配置树：JWT/Redis/Milvus/RAG/飞行上限/预算/HITL。"""
    return runtime_config_tree()


@router.post("/update")
async def update_config(request: UpdateConfigRequest):
    """动态更新配置（仅当前进程内存；重启后仍以 .env 为准）。"""
    updated_fields = []

    if request.anthropic_api_key:
        settings.anthropic_api_key = request.anthropic_api_key
        updated_fields.append("anthropic_api_key")

    if request.anthropic_base_url is not None:
        settings.anthropic_base_url = request.anthropic_base_url
        updated_fields.append("anthropic_base_url")

    if request.openai_api_key:
        settings.openai_api_key = request.openai_api_key
        updated_fields.append("openai_api_key")

    if request.openai_base_url is not None:
        settings.openai_base_url = request.openai_base_url
        updated_fields.append("openai_base_url")

    if request.default_llm_provider:
        if request.default_llm_provider not in ["anthropic", "openai"]:
            raise HTTPException(status_code=400, detail="不支持的 LLM 提供商")
        settings.default_llm_provider = request.default_llm_provider
        updated_fields.append("default_llm_provider")

    if request.default_llm_model:
        settings.default_llm_model = request.default_llm_model
        updated_fields.append("default_llm_model")

    return {"status": "success", "updated_fields": updated_fields}
