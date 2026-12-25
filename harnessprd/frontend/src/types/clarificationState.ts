/**
 * 澄清阶段 UI 状态（由 utils/clarificationState.assessClarificationState 推导）。
 */

export type ClarificationStatus = 'ready' | 'collecting' | 'awaiting_user_reply';

export type ClarificationState = {
  status: ClarificationStatus;
  openQuestions: string[]; // 仍待用户回答的问题
  warnings: string[];
  /** 无 clarification_meta 时为 null，不展示状态标签 */
  statusLabel: string | null;
  needsConfirmBeforeGenerate: boolean; // 是否弹出「确认生成」模态框
};
