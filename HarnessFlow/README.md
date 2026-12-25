# HarnessFlow（编排入口）

> 本目录是 monorepo 内的薄编排层，用于**演示**  
> `harnessPRD → coding-harness → audit-harness` 全链路。  
> 属于工程练习 / 技术验证，请勿理解为已落地的生产编排平台。

用 **Makefile + PowerShell** 串联同级三个子系统：

- **不合并**三个项目，不重写 Job / Run-Task / Audit Worker
- **只做**：工作区约定、阶段状态、调用原生命令、两端人工门禁
- 与已废弃思路 **CodingFlow**（重型 Hub / UI / FULL_MODULES）无关

## 工作区约定

```text
workspaces/<run-id>/
  delivery/          # PRD 导出 ZIP 解压内容
  repo/              # coding --path / audit --repo
  artifacts/         # delivery.zip、requirement.txt、audit-report.*
  logs/              # 每次 CLI 调用日志
  state.json         # 仅记 stage + 路径 + 门禁，不替代子系统状态机
```

`workspaces/CURRENT` 指向当前活跃 run。

## 快速开始

```powershell
cd HarnessFlow
Copy-Item config.example.ps1 config.local.ps1   # 按需改路径
.\harnessflow.ps1 doctor

.\harnessflow.ps1 init -Name demo
.\harnessflow.ps1 import-delivery -Zip ..\path\to\xxx-delivery.zip
.\harnessflow.ps1 confirm-baseline          # 人工：确认 PRD 基线
.\harnessflow.ps1 code-create               # 调 coding-agent create
.\harnessflow.ps1 audit-run                 # 调 audit-harness run（交互确认仍走原 CLI）
.\harnessflow.ps1 confirm-gate -Decision fail
.\harnessflow.ps1 code-fix                  # update --update-mode audit-report
.\harnessflow.ps1 audit-run
.\harnessflow.ps1 confirm-gate -Decision pass
```

等价 Makefile（需本机有 `make` + `pwsh`）：

```bash
make doctor
make init NAME=demo
make import-delivery ZIP=../path/to/delivery.zip
make confirm-baseline
make code-create
make audit-run
make confirm-gate DECISION=fail
make code-fix
make status
```

从已登录的 harnessPRD 直接拉 ZIP：

```powershell
.\harnessflow.ps1 export-prd -SessionId <session_id>
```

原生参数透传（功能不阉割）：

```powershell
.\harnessflow.ps1 code-create -- --executor claude --max-tasks 3
.\harnessflow.ps1 audit-run -- --detach --timeout 1200
```

## 阶段与门禁

| stage | 含义 |
|-------|------|
| `idle` | 空工作区 |
| `delivery_ready` | 已导入交付包 |
| `baseline_confirmed` | 人工确认基线 |
| `coded` / `code_failed` | 编码结束 |
| `await_gate` | 审计已跑，等人工看结论 |
| `gate_failed` | 人工判 fail → 可 `code-fix` |
| `done` | pass 或 accept-risk |

人工门禁不会被脚本自动跳过：

1. `confirm-baseline` — PRD 基线  
2. `confirm-gate` — audit 的 pass / fail / inconclusive / accept-risk  

`inconclusive` 时请先补环境/证据，不要直接 `code-fix`。

## 配置

| 文件 | 作用 |
|------|------|
| `config.example.ps1` | 默认路径模板 |
| `config.local.ps1` | 本机覆盖（gitignore） |
| `secrets.local.ps1` | 密码 / API Key（gitignore） |

默认假设三个子系统与 `HarnessFlow` 同级（即 monorepo 根目录）。

## 前置条件

1. **coding-harness-1base**：已 `pip install -e .`，存在 `.venv\Scripts\coding-agent.exe`  
2. **audit-harness2/audit-harness**：建议在该目录建 venv 并 `pip install -e .`；否则用系统 `python -m app.cli.main`  
3. **harnessPRD**：仅 `export-prd` 需要 API 在跑；也可在 UI 导出 ZIP 后 `import-delivery`  
4. coding / audit 自身的 `.env`、Docker、Codex 等仍按各项目 README 配置——HarnessFlow 不代管

## 与 CodingFlow

| | CodingFlow | HarnessFlow |
|--|------------|-------------|
| 形态 | Python Hub + UI + 多服务联调 | Makefile / `.ps1` |
| 范围 | 还拉 rag-center 等 | 只串三 Harness |
| 侵入 | 易变成第二套编排内核 | 只调原生命令 |

**日常联动用 HarnessFlow 即可；CodingFlow 文件夹没有保留必要**（除非你还依赖其中的旧文档/实验日志，可自行归档后删除）。
