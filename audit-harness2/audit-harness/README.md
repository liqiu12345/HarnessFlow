# Audit Harness

Audit Harness 用于审计 Git 仓库中的 Python 后端项目。它审查代码和变更、执行配置的接口验收，并在终端和本地工作台展示任务进度、发现的问题和验收结果。

## 安装与配置

准备 Python 3.11–3.14 和 Git。被审计的项目至少需要一个 Git 提交。

选择 Docker 临时环境时，请先启动 Docker；如果本机缺少默认镜像（如 `audit-harness/python-basic:3.11`），在 Audit Harness 仓库根目录运行 `bash scripts/build-python-sandbox-images.sh`。

在 Audit Harness 仓库根目录执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
test -f .env || cp .env.example .env
```

### 配置 `audit-harness` 命令

安装后，命令位于 Audit Harness 仓库的 `.venv/bin/`。如果希望在新终端里直接使用 `audit-harness`，把下面一行加入 `~/.zshrc`，并将 `/path/to/audit-harness` 替换为 Audit Harness 仓库的绝对路径：

```bash
export PATH="/path/to/audit-harness/.venv/bin:$PATH"
```

保存后运行 `source ~/.zshrc`，或重新打开终端。使用 Bash 时可将同一行加入 `~/.bashrc`。也可以直接用 `/path/to/audit-harness/.venv/bin/audit-harness` 执行命令，无需修改 shell 配置或激活虚拟环境。

### 配置 `.env`

在 Audit Harness 仓库根目录编辑 `.env`。启用 AI 项目分析、验收套件生成或代码审查时，填写下列模型配置：

| 配置项 | 填写方式 |
| --- | --- |
| `LLM_API_KEY` | 填写模型服务的 API Key，替换 `your-api-key`。 |
| `LLM_MODEL` | 填写服务商提供的模型 ID，替换 `your-model`。 |
| `LLM_BASE_URL` | 默认使用 `https://api.openai.com/v1`。使用其他 OpenAI 兼容服务时，改为该服务的 API 基地址。 |

本地 API 和 Worker 可以使用默认配置启动。需要纯手动接入时，可用 `audit-harness run --manual-config --skip-analysis` 填写项目配置并复用已有验收套件，此时可将 `LLM_API_KEY` 和 `LLM_MODEL` 留空。请将实际密钥保存在 Audit Harness 的本地 `.env` 或进程环境变量中。

## 启动审计

### 方式一：在任意目录指定项目

```bash
audit-harness run --repo /path/to/project
```

使用命令的绝对路径时：

```bash
/path/to/audit-harness/.venv/bin/audit-harness run --repo /path/to/project
```

### 方式二：进入项目目录直接运行

```bash
cd /path/to/project
audit-harness run
```

使用命令的绝对路径时：

```bash
cd /path/to/project
/path/to/audit-harness/.venv/bin/audit-harness run
```

两种方式都会按需自动启动本地 API 和 Worker。首次运行时，按提示选择运行环境、确认项目配置和接口验收内容。可以复用已有套件，也可以核对并确认 AI 生成的验收建议。项目接入材料默认保存在 `.audit-harness/`，后续运行会复用。

## 手动启动本地服务

需要单独启动 API 和 Worker 时，先初始化本机凭证并启动 API：

```bash
audit-harness auth init
audit-harness serve
```

另开一个终端，启动负责执行排队任务的 Worker：

```bash
audit-harness worker
```

服务启动后，可用上面任一方式提交审计。使用自定义监听地址或端口时，为 `serve` 传入对应的 `--host`、`--port`，并与 `.env` 中的 `LOCAL_HOST`、`LOCAL_PORT` 保持一致。升级已有数据库时，先停止服务，再在 Audit Harness 仓库根目录激活虚拟环境并执行 `alembic upgrade head`。

## 日常使用

以下命令在被审计仓库中执行：

```bash
audit-harness run                      # 全量审计
audit-harness run --worktree           # 审计未提交的改动，默认包含未忽略的新文件
audit-harness run --base COMMIT_ID     # 替换为实际提交 ID，审计从该提交（含）到 HEAD 的改动
audit-harness init                     # 只准备项目配置和验收套件
audit-harness check                    # 检查当前项目的配置和运行前提
audit-harness status                   # 查看任务状态
audit-harness logs --follow            # 跟踪任务日志
audit-harness report --full            # 查看详细报告
audit-harness ui                       # 打开本地工作台
```

交互式 `run` 提交后会打开任务详情，并在终端等待结果。用 `--no-browser` 关闭自动打开，用 `--detach` 提交后立即返回。任务完成后，报告默认保存为被审计项目下的 `.audit-harness/reports/<任务编号>/report.md` 和 `report.json`。
