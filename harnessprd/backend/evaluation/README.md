# 评测模块（交付覆盖率 Judge + LangSmith RAG）

离线模块包含两条线：

1. **需求交付覆盖率**：读取 `evals/` 冻结案例与产物，LLM Judge 逐条打分，程序汇总覆盖率。  
   默认：`judge` → `*.auto.json` → `report`。人工阅卷与 LangSmith Judge 上传均非出分前置。
2. **RAG 量化评测**：`rag` 子命令经 LangSmith `evaluate()` 跑真实检索，自定义 Evaluator 计算 Hit@K / MRR。

## 环境

`backend/.env`：

```bash
DEFAULT_LLM_PROVIDER=...
DEFAULT_LLM_MODEL=...
ANTHROPIC_API_KEY=...   # 或 OPENAI_API_KEY 等

# 可选（勿把真实 Key 写入仓库；用 OS 环境变量或 ~/.codingflow/secrets.env）
LANGSMITH_API_KEY=
```

依赖：主 `requirements.txt` + 本目录 `requirements-eval.txt`（含 langsmith）。

## 命令

在 `backend/` 下：

```bash
# 检查案例与产物（务必带对 --case-id）
.venv/bin/python -m evaluation check --case-id approval-001 --attempt-id approval-001-r1-a01

# 本地 Judge
.venv/bin/python -m evaluation judge --case-id approval-001 --attempt-id approval-001-r1-a01

# 汇总报告（不调模型）
.venv/bin/python -m evaluation report --collection-id smoke-001 --stem smoke-001-coverage-latest \
  --attempt-id copywriter-001-r1-a01 \
  --attempt-id approval-001-r1-a01 \
  --attempt-id community-001-r1-a01 \
  --attempt-id copilot-001-r1-a01

# 可选：经 LangSmith 跑 Judge 或只重传
.venv/bin/python -m evaluation judge --case-id approval-001 --attempt-id approval-001-r1-a01 --via-langsmith
.venv/bin/python -m evaluation publish --case-id approval-001 --attempt-id approval-001-r1-a01

# RAG Hit@K / MRR（需 LANGSMITH_API_KEY；对比时改 experiment-prefix）
.venv/bin/python -m evaluation rag --k 5 --experiment-prefix rag-baseline
.venv/bin/python -m evaluation rag --k 5 --experiment-prefix rag-topk8 --dataset ../evals/rag/golden.json
```

## 证据策略（摘要）

- **章节召回**：长文档按 Markdown 章节选取；需求长词切短 + 别名；缺失关键词窗口补洞。  
- **短引用**：quote 宜 ≤40 字连续原文；失败则恢复/纠偏 document。  
- **软降级**：covered 仅在某 applicable_doc 全无可定位引用时降 partial。  
- **双字段**：`model_status` / `final_status`；计分用后者。

细节见 `docs/优化七：需求交付覆盖率评测/03-LangSmith评测与人工校准提示词.md`。

## 主路径

1. `judge`：LLM Judge → 本地 JSON  
2. `report`：批次 Markdown/JSON  
3. `publish`（可选）：上传已有结果，不重调模型  
