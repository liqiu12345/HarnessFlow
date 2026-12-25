# HarnessPRD — 对话式需求工作台

把模糊想法收敛成可交付工程文档：结构化表单 + 澄清对话 → **PRD / 接口文档 / 工程提示词** → 基线确认 → 导出 ZIP。

不是聊天 Demo，而是带任务实体、多 Agent 编排、人审门禁与评测闭环的需求交付系统。

## 能做什么

- **结构化输入**：表单收集产品名、用户、MVP、页面等；澄清对话回填摘要，**摘要才是生成事实源**
- **后台长任务**：`GenerationJob` 与浏览器解耦，刷新可重连；取消 ≠ 断线
- **Supervisor-Worker 协作**：主管只路由；Researcher / Writer / Critic 分工；轻量 A2A 信封 + CoT（`reasoning` / `result`）
- **人在环（HITL）**：图内 `interrupt` / `resume`；WebSocket 推审批；Harness 断言失败可强制再审
- **安全与门禁**：Worker 工具白名单；结构门禁 + Harness 断言（检索 / 越权 / 草稿非空等）
- **RAG 与记忆**：知识上传即时索引；BM25 + 向量 RRF；Milvus 记忆 + Dreaming 离线巩固
- **MCP**：本系统既是 Server（暴露检索/记忆/门禁），也是 Client（stdio 调外部 Utility）
- **可观测与评测**：阶段 / Token 预算 / `run_summary`；LangSmith Dataset 上跑 Hit@K、MRR 与覆盖率 Judge
- **多用户隔离**：JWT（admin / member），按 `user_id` 隔离，不做共编

外部依赖（Redis / Milvus / HITL）默认开启；挂了自动降级，不挡主流程。无 LLM Key 时可设 `LLM_PROVIDER_MODE=mock` 演示全链。

## 技术栈

| 层 | 选型 |
|----|------|
| 后端 | Python · FastAPI · LangChain / LangGraph · SQLite |
| 可选 | Redis（任务快照）· Milvus / Lite（向量）· LangSmith（评测） |
| 前端 | React · TypeScript · Vite |
| 协议 | REST（短请求）+ WebSocket（进度 / HITL / 取消） |

## 快速开始

### 1. 后端

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env：填入 LLM API KEY（及可选 LANGSMITH_API_KEY）
uvicorn main:app --reload
```

种子账号（首次启动自动创建）：

| 用户 | 密码 | 角色 |
|------|------|------|
| `admin` | `admin123` | admin |
| `member` | `member123` | member |

### 2. 前端

```bash
cd frontend
npm install
npm run dev
```

打开 **http://localhost:5173/v2**（需登录）。

### 环境变量（节选）

`backend/.env`（完整见 `.env.example`）：

```
ANTHROPIC_API_KEY=...
OPENAI_API_KEY=...
DEFAULT_LLM_PROVIDER=anthropic
JWT_SECRET=harnessprd-dev-secret-change-me
# 可选
LANGSMITH_API_KEY=...
LLM_PROVIDER_MODE=real   # mock 可无 Key 演示
```

## 使用流程

1. 登录 `/v2/login`
2. 结构化表单 → 澄清对话（摘要回填）
3. 可选：上传知识库（立即索引进 RAG）
4. 创建 Job 生成 PRD（WebSocket 看阶段 / Agent 对话 / 工具轨迹；刷新可重连）
5. 人审通过后确认需求基线
6. 派生接口文档 / 提示词套件
7. 导出 delivery ZIP（含 `quality-report.md`）

## 架构要点

| 能力 | 落点 |
|------|------|
| JWT + 用户隔离 | `api/auth.py` · `api/deps.py` · `session_service` |
| Job + WebSocket | `api/jobs.py` · `api/ws.py` · 前端 `jobWs.ts` |
| 事件 / 人审端口 | `services/ports.py` |
| 取消 / 飞行上限 | `job_service` · `job_runner` |
| Supervisor-Worker 图 | `services/graphs/prd_graph.py` |
| A2A / 白名单 / CoT | `graphs/a2a.py` · `tool_policy.py` · Worker 终回合 JSON |
| HITL + Harness | 图内 interrupt · `harness_assert.py` |
| RAG | `services/rag/*` · `POST /api/knowledge/upload` |
| Dreaming | `services/dreaming.py` · `POST /api/knowledge/memory/dream` |
| MCP Server / Client | `mcp_server.py` · `services/mcp_client.py` |
| Redis 快照 | `services/redis_snapshot.py`（挂了跳过） |
| 运行时配置树 | `GET /api/config/runtime` |

更细的读码路径见 [`源码阅读顺序.md`](./源码阅读顺序.md)；能力口述见 [`docs/v3能力说明与发言稿.txt`](./docs/v3能力说明与发言稿.txt)。

## 评测与 MCP 演示

```bash
cd backend

# RAG：LangSmith Dataset + Hit@K / MRR（需 LANGSMITH_API_KEY）
python -m evaluation rag --k 5 --experiment-prefix rag-baseline

# 需求覆盖率 Judge（本地为主；可加 --via-langsmith）
python -m evaluation judge --case-id approval-001 --attempt-id approval-001-r1-a01

# MCP Client：list / call 外部 Utility
python -m services.mcp_client list
python -m services.mcp_client call get_utc_time
```

评测说明：`backend/evaluation/README.md` · MCP：`docs/MCP-Client说明与发言稿.txt`

## 项目结构

```
harnessprd/
├── backend/                 # FastAPI：鉴权 / Job / 会话 / RAG / Graph / MCP / 评测
│   ├── api/
│   ├── services/
│   │   ├── graphs/          # 协作图、A2A、白名单、工具
│   │   ├── rag/
│   │   ├── mcp_client.py
│   │   ├── harness_assert.py
│   │   └── dreaming.py
│   ├── mcp_server.py
│   ├── mcp_ext/             # 外部风格 Utility MCP（Client 默认目标）
│   └── evaluation/
├── frontend/                # React 工作台（入口 /v2）
├── skills/                  # PRD / API Docs / Prompts 规范包
├── config/skills.yaml
├── evals/                   # 冻结案例与 rubric
├── docs/
└── 源码阅读顺序.md
```

## 澄清对话覆盖的基础问题

产品名称、一句话目标、目标用户、MVP 功能、后续版本意向、页面、风格、端形态、登录、数据库等。
