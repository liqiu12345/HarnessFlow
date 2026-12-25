/**
 * 需求就绪度结果类型（与后端 requirements_readiness 返回结构一致）。
 */

export type ReadinessCheckItem = {
  id: string; // 如 summary.product_name
  label: string;
  passed: boolean;
  severity: 'blocker' | 'warning';
  detail?: string; // 未通过时的提示
  fieldHint?: string; // 可选：定位到表单字段
};

export type ReadinessResult = {
  score: number; // 0-100；有 blocker 时后端会封顶 59
  blockers: ReadinessCheckItem[];
  warnings: ReadinessCheckItem[];
  checks: ReadinessCheckItem[]; // 全量检查项，供面板渲染
};
