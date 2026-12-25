/**
 * V2 视图状态工具。
 *
 * viewState 决定 AppV2 渲染哪一屏；本文件负责：
 * - 澄清消息可见性过滤
 * - 从持久化会话「修复」过期/不一致的 viewState
 * - 判断当前是否处于文档生成/审核阶段
 */
import type { Message } from '../types';
import type { V2SessionData, V2ViewState } from '../services/sessionService';

/** 澄清区展示用：去掉 system，并去掉首条（通常是注入的种子上下文）。 */
export function getVisibleClarificationMessages(messages: Message[]): Message[] {
  return messages.filter((m) => m.role !== 'system').slice(1);
}

/** 是否已有真实澄清对话内容（用于决定能否停在 chatting）。 */
export function hasClarificationContent(messages: Message[]): boolean {
  return getVisibleClarificationMessages(messages).some((m) => m.content?.trim());
}

/**
 * 加载会话后纠偏 viewState。
 *
 * 典型问题：上次停在 chatting 但消息被清空；或 viewState 仍是 form
 * 但已有 PRD/API/Prompts 正文——应跳到对应 review-*。
 */
export function repairStaleViewState(session: V2SessionData): V2ViewState {
  const viewState = session.viewState || 'form';
  const messages = session.messages || [];

  // 标称在聊天，实际没有可展示澄清内容 → 退回表单
  if (viewState === 'chatting' && !hasClarificationContent(messages)) {
    return 'form';
  }

  // 非 form 的状态信任持久化值（生成中/审核中等）
  if (viewState !== 'form') {
    return viewState;
  }

  // form 但已有产物：按「最新下游」优先跳转
  const hasPrd = Boolean(session.prdContent?.trim());
  const hasApiDocs = Boolean(session.apiDocsContent?.trim());
  const hasPrompts = Boolean(session.promptsContent?.trim());

  if (hasPrompts) return 'review-prompts';
  if (hasApiDocs) return 'review-api-docs';
  if (hasPrd) return 'review-prd';
  // 结构化入口且已有澄清 → 回到聊天
  if (hasClarificationContent(messages) && session.entryMode === 'structured') return 'chatting';
  return 'form';
}

/** 是否处于文档相关阶段（生成中或审核中），用于布局/导航高亮。 */
export function isDocumentStage(viewState: V2ViewState): boolean {
  return (
    viewState === 'generating-prd' ||
    viewState === 'review-prd' ||
    viewState === 'generating-api-docs' ||
    viewState === 'review-api-docs' ||
    viewState === 'generating-prompts' ||
    viewState === 'review-prompts'
  );
}
