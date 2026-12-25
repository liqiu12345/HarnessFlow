# harnessprd 评测数据（优化七）

固定案例 → 平台采集 → 本地 LLM Judge → 报告。（LangSmith 发布可选。）

设计说明见 `docs/优化七：需求交付覆盖率评测/`。

## 目录

```text
evals/
  cases/<case_id>/<version>/   # input / requirements / case-manifest / PLATFORM_FILL
  rubric/                      # 覆盖判定规则
  artifacts/                   # 平台导出快照
  reviews/                     # *.auto.json（主成绩）；*.human.json（可选抽查）
  reports/                     # evaluation report 产出
```

## 案例

| 案例 | 版本 | 前端按钮 |
| --- | --- | --- |
| copywriter-001 | v1 | 评测·文案助手 |
| approval-001 | v1 | 评测·审批流 |
| community-001 | v1 | 评测·内容社区 |
| copilot-001 | v1 | 评测·AI助手 |

前端数据：`frontend/src/evals/frozenCases.ts`（须与各 `input.json#/form` 同步）。

## 标准流程

1. 平台：评测冻结一键回填 → **跳过澄清** → 生成三份文档 → 导出。
2. 快照放到 `artifacts/<collection>/<case>/<attempt>/`，补 `run-record.json`。
3. 评分与报告：

```bash
cd backend
.venv/bin/python -m evaluation judge --case-id approval-001 --attempt-id approval-001-r1-a01
.venv/bin/python -m evaluation report --collection-id smoke-001 --stem smoke-001-coverage-latest \
  --attempt-id copywriter-001-r1-a01 \
  --attempt-id approval-001-r1-a01 \
  --attempt-id community-001-r1-a01 \
  --attempt-id copilot-001-r1-a01
```

主成绩：`reviews/*.auto.json` + `reports/*`。  
`--case-id` 必须与 attempt 对应（默认是 copywriter）。  
`publish` / `--via-langsmith`、人工 `*.human.json` 均为可选。

## 覆盖率口径（摘要）

- 单包：`covered / 需求总数`（partial/missing/conflict = 0）  
- 批次：各包覆盖率算术平均  
- 最新批次报告：`reports/smoke-001-coverage-latest.md`
