# HarnessFlow

> 工程练习仓库：把「需求澄清 → 编码执行 → 审计回修」串成一条可演示流水线。  
> **定位是可复现的技术验证与面试作品**，不是已上线的生产交付系统。

薄编排层 `HarnessFlow/` 用 Makefile + PowerShell 串联三个相对独立的子系统，**不合并代码、不重写**各子系统内部的 Job / Worker：

| 目录 | 角色 | 想讲清的难点 |
|------|------|----------------|
| `harnessprd/` | 需求/PRD 工作台 | 多步 LLM 编排、Token 预算、可观测与评测闭环 |
| `coding-harness-1base/` | 编码 Agent | Planner/Executor 边界、失败重试与产物治理 |
| `audit-harness2/` | 审计 Harness | 沙箱执行、规则审计、与编码侧的回修闭环 |
| `HarnessFlow/` | 编排入口 | 工作区约定、阶段状态机、**两端人工门禁**（不自动跳过） |

## 亮点（建议从这里讲）

1. **编排克制**：只约定 workspace / stage / 原生命令透传，避免做成「第二套编排内核」。
2. **人机门禁**：`confirm-baseline` 与 `confirm-gate` 强制人工决策；`inconclusive` 时不盲目 `code-fix`。
3. **子系统可拆可合**：三个 Harness 各自有完整 README；本仓库把路径关系理顺，方便一次 clone 演示全链路。
4. **失败可回修**：审计 fail → 编码 `update` → 再审计，体现闭环而不是单次生成。

## 仓库结构

```text
.
├── HarnessFlow/              # 编排 CLI / Makefile
├── harnessprd/               # PRD / 文档生成子系统
├── coding-harness-1base/     # 编码 Agent
└── audit-harness2/           # 审计（含 audit-harness/ 实现目录）
```

本地默认约定：三个子系统与 `HarnessFlow/` **同级**（即本仓库根目录）。复制配置：

```powershell
cd HarnessFlow
Copy-Item config.example.ps1 config.local.ps1
# 密钥请用环境变量或 secrets.local.ps1（已 gitignore），不要提交真实 Key
```

更细的启动步骤见 [`HarnessFlow/README.md`](./HarnessFlow/README.md) 与各子目录 README。

## 使用边界（分寸）

- 依赖本机 Docker / 模型 API / Codex 等外部条件；缺依赖时链路会降级或失败，属预期。
- 种子账号、演示 Token 预算、规则包等服务于**可演示性**，不代表生产级多租户/合规方案。
- 云厂商 API Key、LangSmith Key 等必须放在本机环境变量或 gitignore 文件中。

## License / 用途

个人学习与面试演示用途。若引用思路，请注明来源并自行评估安全与合规。
