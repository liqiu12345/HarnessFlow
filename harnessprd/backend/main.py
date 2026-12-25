"""
FastAPI 应用入口。

职责：
1. 创建 app、初始化 SQLite
2. 挂载请求 ID / CORS 中间件
3. 注册 conversation / jobs / config / session / documents 路由
4. 提供根路径与健康检查

启动示例（在 backend/ 目录）：
    uvicorn main:app --reload
"""

import logging  # 标准库日志，级别来自 settings.log_level

from fastapi import FastAPI  # Web 框架：路由、中间件、OpenAPI
from fastapi.middleware.cors import CORSMiddleware  # 允许前端跨域访问 API
from core.config import settings  # 全局配置（.env + Settings）
from api.jobs import router as jobs_router  # 异步生成 Job API
from api.conversation import router as conversation_router  # 澄清对话与流式生成 API
from api.config import router as config_router  # LLM 配置查询/更新 API
from api.session import router as session_router  # 方案（会话）持久化与导出
from api.documents import router as documents_router  # 文档版本链 API
from api.auth import router as auth_router  # JWT 登录注册
from api.ws import router as ws_router  # V2 Job WebSocket
from api.knowledge import router as knowledge_router  # 用户知识库 / RAG
from api.mcp import router as mcp_router  # MCP Client：调用外部 Utility MCP
from db.database import init_db  # 建表与启动时清理僵死 Job
from middleware.flow_run_token import FlowRunTokenMiddleware  # 可选校验 X-Flow-Run-Token
from middleware.request_id import RequestIdMiddleware  # 注入/回传 X-Request-ID

# 按配置设置根日志级别（INFO/DEBUG 等）
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))

# 创建应用实例；title/description 会出现在 /docs Swagger
app = FastAPI(
    title="HarnessPRD API",
    description="对话式需求收集平台 API（V2 主链）",
    version="2.0.0",
)

# 进程启动时确保 data/sessions.db 与表结构就绪
init_db()

# skills 索引（失败不挡启动）
try:
    from services.rag.indexer import index_skills

    index_skills()
except Exception:
    logging.getLogger(__name__).warning("skills 初次索引失败，将在检索时降级", exc_info=True)

# 最先加入的中间件在请求进入时后执行（Starlette 栈），此处用于贯通 request_id
app.add_middleware(RequestIdMiddleware)
app.add_middleware(FlowRunTokenMiddleware, settings=settings)

# 允许前端开发服（5173/3000 等）携带 Cookie 并访问全部方法与头
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,  # 来自 cors_origins 逗号分隔字符串
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载业务路由（各 router 自带 prefix，如 /api/conversation）
app.include_router(auth_router)
app.include_router(conversation_router)
app.include_router(jobs_router)
app.include_router(config_router)
app.include_router(session_router)
app.include_router(documents_router)
app.include_router(ws_router)
app.include_router(knowledge_router)
app.include_router(mcp_router)


@app.get("/")
async def root():
    """根路径探活：确认服务进程在跑，并返回版本号。"""
    return {"message": "HarnessPRD API 运行中", "version": "2.0.0"}


@app.get("/health")
async def health_check():
    """健康检查：给本地脚本 / 反向代理做存活探测。"""
    return {"status": "healthy"}


if __name__ == "__main__":
    # 允许 python main.py 直接启动（生产更常用 uvicorn CLI）
    import uvicorn

    uvicorn.run(app, host=settings.host, port=settings.port)
