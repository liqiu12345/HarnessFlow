# copywriter-001 平台填表对照

目标：跳过澄清，第一步就把冻结 `form` 填全，保证与评测输入一致。

## 推荐操作（一键回填）

1. 新建方案，名称建议：`copywriter-001-r1`
2. 在「结构化需求录入」页点 **评测冻结 → 评测·文案助手**（不要只点行业模板）
3. 确认下方提示：`已填入评测冻结输入 copywriter-001/v1`
4. **跳过需求澄清**，直接生成 PRD
5. 基线确认（不手改需求）→ API 文档 → 提示词 → 导出 ZIP
6. 确认导出无 stale；保存快照到 `evals/artifacts/...`
7. 直接跑自动评分：`cd backend && .venv/bin/python -m evaluation judge --attempt-id ...`（无需人工阅卷）

前端回填数据在 `frontend/src/evals/frozenCases.ts`，须与本目录 `input.json#/form` 保持同步。

## 禁止

- 不要把 `requirements.json` 贴进表单或对话  
- 不要在澄清里采纳 JSON 未写明的新规则（要改就升 v2）
