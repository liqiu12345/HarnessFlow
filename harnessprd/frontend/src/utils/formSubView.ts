/**
 * 入口模式 EntryMode → 表单子视图 FormSubView。
 * 用于从会话恢复时打开对应的「结构化 / 导入 PRD / 导入 Prompts」面板。
 */
import type { EntryMode, FormSubView } from '../services/sessionService';

export function entryModeToFormSubView(entryMode: EntryMode): FormSubView {
  switch (entryMode) {
    case 'structured':
      return 'structured';
    case 'prd':
      return 'import-prd';
    case 'prompts':
      return 'import-prompts';
    default:
      return 'structured';
  }
}
