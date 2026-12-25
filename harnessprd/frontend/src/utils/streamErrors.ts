/**
 * 流式/生成错误文案格式化。
 * 统一处理 StreamError（含 TOKEN_BUDGET_EXCEEDED）与普通 Error。
 */
import { StreamError } from '../services/api';
import type { PrdGenerationStage } from '../types';
import { getPrdFailureStageLabel } from './generationSteps';

/** 取出用户可读错误消息；预算超限时直接用后端原文 */
export function getErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof StreamError) {
    if (error.code === 'TOKEN_BUDGET_EXCEEDED') {
      return error.message;
    }
    if (error.message.trim()) {
      return `${fallback}：${error.message}`;
    }
  }
  if (error instanceof Error && error.message.trim()) {
    return `${fallback}：${error.message}`;
  }
  return fallback;
}

/** 从 StreamError 取 request_id，便于展示「反馈时请带上」 */
export function getErrorRequestId(error: unknown): string | null {
  if (error instanceof StreamError && error.request_id) {
    return error.request_id;
  }
  return null;
}

/** PRD 生成失败横幅：阶段名 + 已等待秒数 */
export function formatPrdGenerationFailure(
  stage: PrdGenerationStage,
  elapsedSeconds: number,
  error: unknown,
): string {
  if (error instanceof StreamError && error.code === 'TOKEN_BUDGET_EXCEEDED') {
    return error.message;
  }
  return `生成在「${getPrdFailureStageLabel(stage)}」阶段失败 · 已等待 ${elapsedSeconds}s`;
}
