"""
全局配置模块（V2 最大完整版默认）。

从 backend/.env 加载环境变量，经 pydantic-settings 校验后暴露为 settings 单例。
业务代码应 import settings，而不是自己读 os.environ。

策略约定：
- HITL / Redis / Milvus 默认全部开启（完整主链）
- 任一外部依赖连不上 → 自动降级，不挡主流程，并写入 run_summary.degradation
"""

from pathlib import Path  # 定位 .env 绝对路径
from typing import List  # CORS 列表类型

from dotenv import load_dotenv  # 提前把 .env 注入进程环境
from pydantic import AliasChoices, Field  # 字段别名：兼容旧环境变量名
from pydantic_settings import BaseSettings  # 从环境变量填充的配置基类


# backend/.env（本文件在 core/，parents[1] = backend/）
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
# 项目外共享密钥（不进仓库）；再加载 backend/.env
# override=False：已存在的系统/用户环境变量优先，.env 只补缺
SHARED_SECRETS = Path.home() / ".codingflow" / "secrets.env"
if SHARED_SECRETS.is_file():
    load_dotenv(SHARED_SECRETS, override=False)
load_dotenv(ENV_FILE, override=False)


class Settings(BaseSettings):
    """运行时配置：LLM、JWT、Redis、Milvus、RAG、HITL、飞行上限、预算。"""

    # ---------- AI API 凭证与网关 ----------
    anthropic_api_key: str = ""  # Anthropic 官方 API Key
    anthropic_auth_token: str = ""  # 部分网关用 Bearer Token，优先于 api_key
    anthropic_base_url: str = ""  # 自定义 Anthropic 兼容网关地址，空则用官方
    openai_api_key: str = Field(
        default="",
        # 兼容 DeepSeek 专用变量名：DEEPSEEK_API_KEY
        validation_alias=AliasChoices("OPENAI_API_KEY", "DEEPSEEK_API_KEY"),
    )
    openai_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_BASE_URL", "DEEPSEEK_BASE_URL"),
    )

    # ---------- 默认选用哪家模型 ----------
    # anthropic 或 openai（DeepSeek 走 openai 兼容协议）
    default_llm_provider: str = "anthropic"
    default_llm_model: str = Field(
        default="claude-3-5-sonnet-20241022",
        # 同时接受 DEFAULT_LLM_MODEL / ANTHROPIC_MODEL / DEEPSEEK_MODEL
        validation_alias=AliasChoices(
            "DEFAULT_LLM_MODEL", "ANTHROPIC_MODEL", "DEEPSEEK_MODEL"
        ),
    )

    # ---------- HTTP 服务监听 ----------
    host: str = "0.0.0.0"  # 监听所有网卡，便于局域网访问
    port: int = 8000  # 与前端默认代理/文档地址一致

    # ---------- CORS：逗号分隔的前端 Origin ----------
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # ---------- 观测与日志 ----------
    log_llm_metrics: bool = True  # 是否打印 LLM 步骤耗时 / Token 摘要
    log_level: str = "INFO"

    # ---------- Token 预算（与 token_estimator 配合） ----------
    context_budget_tokens: int = 120000  # 整次运行上下文总预算
    chat_history_budget: int = 60000  # 对话历史可占用的上限
    single_call_input_budget: int = 100000  # 单次 LLM 调用输入上限
    token_budget_mode: str = "warn"  # warn=超限告警；也可配置为硬拦截
    token_estimator: str = "tiktoken"  # 本地估算器实现名
    token_encoding: str = "cl100k_base"  # tiktoken 编码

    # ---------- JWT / 多用户隔离（V2 必开） ----------
    jwt_secret: str = "harnessprd-dev-secret-change-me-32b"  # 生产务必更换；长度建议 ≥32
    jwt_expire_minutes: int = 60 * 24 * 7  # 默认 7 天，便于本地演示
    seed_admin_username: str = "admin"  # 空库种子管理员
    seed_admin_password: str = "admin123"
    seed_member_username: str = "member"  # 空库种子普通用户
    seed_member_password: str = "member123"

    # ---------- 飞行任务上限（进程内 Semaphore） ----------
    max_inflight_jobs: int = 3  # 同时跑的 Job 数；超限排队，不丢任务

    # ---------- Redis 快照（默认开；连不上则跳过，SQLite 仍权威） ----------
    redis_url: str = "redis://localhost:6379/0"  # 默认本机 Redis
    redis_enabled: bool = True  # 完整版默认开启；挂了 degrade skip

    # ---------- Milvus / RAG（默认开；挂了降级 BM25 + 本地向量） ----------
    # 默认 prefer_lite=true：业务 RAG / 记忆都走本机 Milvus Lite，不连 Docker
    milvus_prefer_lite: bool = True
    milvus_uri: str = "http://localhost:19530"  # 仅 milvus_prefer_lite=false 时优先连远程
    milvus_enabled: bool = True  # 完整版默认开启；挂了 milvus_degraded=true
    rag_embedding_model: str = "local-hash"  # 无外部 embedding API 也能跑
    rag_chunk_size: int = 800  # 分块字符窗口
    rag_chunk_overlap: int = 120  # 块间重叠，保上下文
    rag_top_k: int = 8  # 检索返回条数

    # ---------- HITL 人在环（默认开；超时视为 approve，不堵死） ----------
    hitl_enabled: bool = True  # PRD 结束后经 WS 等人审
    hitl_timeout_seconds: int = 600  # 10 分钟无决策 → timeout→approve

    # ---------- LangGraph checkpointer（HITL interrupt 持久化） ----------
    # sqlite=进程重启可 resume；memory=仅进程内（旧行为）
    langgraph_checkpointer: str = "sqlite"
    langgraph_checkpoint_sqlite_path: str = ""  # 空=backend/data/langgraph_checkpoints.sqlite

    # ---------- LLM Provider：real | mock（无 KEY 时可用 mock 演示全链） ----------
    llm_provider_mode: str = "real"

    # ---------- MCP Client（默认连本仓库 mcp_ext Utility Server，也可指向任意 stdio MCP） ----------
    mcp_client_enabled: bool = True  # Agent / API 是否允许经 Client 调外部 MCP
    mcp_stdio_command: str = ""  # 空=默认 python mcp_ext/utility_server.py
    mcp_stdio_args: str = ""  # 空格分隔参数；仅当 mcp_stdio_command 非空时生效

    # ---------- Flow run lease（可选；与 CodingFlow X-Flow-Run-Token 对齐） ----------
    flow_token: str = ""
    flow_run_token_secret: str = ""
    flow_require_run_token: bool = False

    class Config:
        env_file = ENV_FILE  # pydantic 再次确认 env 文件
        case_sensitive = False  # KEY 大小写不敏感
        extra = "ignore"  # .env 里多余键忽略，避免启动失败

    @property
    def cors_origins_list(self) -> List[str]:
        """把逗号分隔的 cors_origins 转成中间件需要的 list。"""
        return [origin.strip() for origin in self.cors_origins.split(",")]

    @property
    def anthropic_credential(self) -> str:
        """优先 auth_token，否则 api_key——兼容直连与网关两种鉴权。"""
        return self.anthropic_auth_token or self.anthropic_api_key


# 进程级单例：所有模块 `from core.config import settings`
settings = Settings()
