# community-001 平台填表

1. 新建方案，名称建议：`community-001-r1`
2. 点 **评测冻结 → 对应按钮**（不要只点行业模板）
3. 跳过澄清 → 生成 PRD → 基线确认 → API → 提示词 → 导出
4. 快照放到 `evals/artifacts/.../community-001-r1-a01/`
5. `cd backend && .venv/bin/python -m evaluation judge --attempt-id community-001-r1-a01`
