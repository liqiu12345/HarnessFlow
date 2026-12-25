/**
 * 需求摘要差异项：澄清回填或模板切换后，展示 before/after。
 */
export type SummaryDiffItem = {
  path: string; // 字段路径，如 mvp_features[0].name
  changeType: 'added' | 'removed' | 'modified';
  before: string;
  after: string;
};
