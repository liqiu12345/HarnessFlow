/**
 * PRD 基线工具。
 *
 * 「基线确认」把某一版 PRD 钉死为下游 API Docs / Prompts 的输入。
 * 若版本号或内容哈希变化，应撤销基线，避免下游基于过期 PRD 生成。
 */

/** 计算正文短哈希（SHA-256 前 16 hex），用于基线内容指纹。 */
export async function shortContentHash(content: string): Promise<string> {
  const data = new TextEncoder().encode(content); // UTF-8 字节
  const digest = await crypto.subtle.digest('SHA-256', data); // Web Crypto
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
    .slice(0, 16); // 截短，足够检测变更
}

/**
 * 是否应撤销已确认的基线。
 *
 * 条件：曾经确认过，且（当前版本 id 变了 或 内容哈希变了）。
 */
export function shouldRevokeBaseline(params: {
  confirmed: boolean;
  confirmedVersionId: string | null | undefined;
  currentVersionId: string | null | undefined;
  confirmedContentHash: string | null | undefined;
  currentContentHash: string | null | undefined;
}): boolean {
  if (!params.confirmed) return false; // 从未确认则无需撤销
  // 版本槽指向了另一版
  if (
    params.confirmedVersionId &&
    params.currentVersionId &&
    params.confirmedVersionId !== params.currentVersionId
  ) {
    return true;
  }
  // 同版本 id 但正文被改过（或 checkpoint 内容变化）
  if (
    params.confirmedContentHash &&
    params.currentContentHash &&
    params.confirmedContentHash !== params.currentContentHash
  ) {
    return true;
  }
  return false;
}
