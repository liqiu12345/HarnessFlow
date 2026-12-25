/**
 * 交付阶段操作门禁（前端）。
 *
 * 与后端 delivery_guards 对齐：按钮灰显前先用本函数判断，
 * 避免用户点到后端再收到 400。
 */
import type { EntryMode, RequirementsSummary } from '../services/sessionService';
import type { Message } from '../types';
import type { ReadinessResult } from '../types/readiness';
import type { ClarificationState } from '../types/clarificationState';

/** 受门禁控制的用户动作 */
export type StageAction =
  | 'generate_prd'
  | 'generate_api_docs'
  | 'generate_prompts'
  | 'export_bundle';

/** 门禁所需的会话上下文切片 */
export type DeliveryContext = {
  entryMode: EntryMode;
  requirementsSummary: RequirementsSummary | null;
  messages: Message[];
  readiness?: ReadinessResult;
  clarificationState?: ClarificationState;
  prdBaselineConfirmed?: boolean;
  prdContent?: string;
  apiDocsContent?: string;
  promptsContent?: string;
};

export type ActionGateResult = {
  allowed: boolean;
  reason?: string; // 不允许时给 UI 的提示文案
};

/** 判断当前上下文是否允许执行某交付动作 */
export function canPerformAction(ctx: DeliveryContext, action: StageAction): ActionGateResult {
  switch (action) {
    case 'generate_prd': {
      // 生成 PRD 最低要求：已有结构化摘要
      if (!ctx.requirementsSummary) {
        return { allowed: false, reason: '缺少结构化需求摘要' };
      }
      return { allowed: true };
    }
    case 'generate_api_docs': {
      // API 文档依赖已确认的 PRD 基线
      if (!ctx.prdBaselineConfirmed) {
        return { allowed: false, reason: '请先确认需求基线' };
      }
      if (!ctx.prdContent?.trim()) {
        return { allowed: false, reason: 'PRD 内容为空' };
      }
      return { allowed: true };
    }
    case 'generate_prompts': {
      // Prompts 同样依赖 PRD 基线
      if (!ctx.prdBaselineConfirmed) {
        return { allowed: false, reason: '请先确认需求基线' };
      }
      if (!ctx.prdContent?.trim()) {
        return { allowed: false, reason: 'PRD 内容为空' };
      }
      return { allowed: true };
    }
    case 'export_bundle': {
      // 任一产物有正文即可导出 ZIP
      const hasContent = Boolean(
        ctx.prdContent?.trim() || ctx.apiDocsContent?.trim() || ctx.promptsContent?.trim(),
      );
      if (!hasContent) {
        return { allowed: false, reason: '没有可导出的文档内容' };
      }
      return { allowed: true };
    }
    default:
      return { allowed: true };
  }
}
